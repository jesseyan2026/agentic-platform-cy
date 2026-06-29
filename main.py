from __future__ import annotations
import asyncio
import json
import os
import uuid
import yaml
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

import config
from schemas import TaskConfig, RunRequest, RunInfo, WSMessage, Trajectory
from environment import MockEnvironment
from agent import AgentController
from judge import JudgeEngine
import storage

# ── Active WebSocket connections ─────────────────────────────

_ws_connections: dict[str, WebSocket] = {}
_active_runs: dict[str, dict] = {}  # run_id -> {task, env, trajectory, ...}


# ── Lifespan ─────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    await storage.init_db()
    await _load_task_files()
    yield

app = FastAPI(title="Agentic Task Platform", lifespan=lifespan)


# ── Task Loading ─────────────────────────────────────────────

async def _load_task_files():
    tasks_dir = Path(__file__).parent / "tasks"
    if not tasks_dir.exists():
        return
    for f in sorted(tasks_dir.glob("*.yaml")):
        with open(f) as fh:
            data = yaml.safe_load(fh)
        task = TaskConfig(**data)
        await storage.save_task(task)


# ── REST API ─────────────────────────────────────────────────

@app.get("/api/tasks")
async def api_list_tasks():
    tasks = await storage.list_tasks()
    return [t.model_dump() for t in tasks]


@app.get("/api/tasks/{task_id}")
async def api_get_task(task_id: str):
    task = await storage.load_task(task_id)
    if not task:
        return {"error": "Task not found"}
    return task.model_dump()


@app.post("/api/runs")
async def api_create_run(req: RunRequest):
    task = await storage.load_task(req.task_id)
    if not task:
        return {"error": "Task not found"}

    run_id = f"run_{uuid.uuid4().hex[:8]}"
    run_info = await storage.create_run(run_id, req.task_id, req.agent_mode)
    _active_runs[run_id] = {"task": task, "status": "running"}
    asyncio.create_task(_execute_run(run_id, task, req.agent_mode))
    return run_info.model_dump()


@app.get("/api/runs")
async def api_list_runs():
    runs = await storage.list_runs()
    return [r.model_dump() for r in runs]


@app.get("/api/runs/{run_id}")
async def api_get_run(run_id: str):
    run = await storage.get_run(run_id)
    if not run:
        return {"error": "Run not found"}
    return run.model_dump()


@app.get("/api/runs/{run_id}/trajectory")
async def api_get_trajectory(run_id: str):
    traj = await storage.get_run_trajectory(run_id)
    if not traj:
        return {"error": "Trajectory not found"}
    return traj.model_dump()


@app.post("/api/runs/{run_id}/judge")
async def api_judge(run_id: str):
    traj = await storage.get_run_trajectory(run_id)
    if not traj:
        return {"error": "No trajectory to judge"}

    info = _active_runs.get(run_id)
    if not info:
        return {"error": "Run context not found (server restarted?)"}

    task: TaskConfig = info["task"]
    env: MockEnvironment = info["env"]
    engine = JudgeEngine(task, env, traj)
    result = await engine.judge()
    await storage.update_run_judge(run_id, result)

    await _broadcast(run_id, WSMessage(type="judge", data=result.model_dump()))
    return result.model_dump()


@app.get("/api/runs/{run_id}/export")
async def api_export(run_id: str):
    traj = await storage.get_run_trajectory(run_id)
    judge = await storage.get_run_judge(run_id)
    if not traj:
        return {"error": "Trajectory not found"}
    export = {"trajectory": traj.model_dump()}
    if judge:
        export["judge_result"] = judge.model_dump()
    return export


@app.get("/api/config")
async def api_get_config():
    return {
        "llm_api_key_set": bool(config.LLM_API_KEY),
        "llm_base_url": config.LLM_BASE_URL,
        "llm_model": config.LLM_MODEL,
        "default_agent_mode": config.DEFAULT_AGENT_MODE,
        "max_steps": config.MAX_STEPS,
    }


# ── WebSocket ───────────────────────────────────────────────

@app.websocket("/ws/{run_id}")
async def ws_endpoint(websocket: WebSocket, run_id: str):
    await websocket.accept()
    _ws_connections[run_id] = websocket
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        _ws_connections.pop(run_id, None)


async def _broadcast(run_id: str, msg: WSMessage):
    ws = _ws_connections.get(run_id)
    if ws:
        try:
            await ws.send_text(msg.model_dump_json())
        except Exception:
            _ws_connections.pop(run_id, None)


# ── Run Execution ────────────────────────────────────────────

async def _execute_run(run_id: str, task: TaskConfig, agent_mode: str):
    env = MockEnvironment()
    knowledge = task.knowledge_spec.inline if task.knowledge_spec else []
    env.init_from_spec(task.environment_spec.init_state, knowledge)
    _active_runs[run_id]["env"] = env

    async def on_step(msg: WSMessage):
        await _broadcast(run_id, msg)

    controller = AgentController(task=task, env=env, on_step=on_step)

    try:
        trajectory = await controller.run(mode=agent_mode)
        _active_runs[run_id]["trajectory"] = trajectory
        await storage.update_run_trajectory(run_id, trajectory)

        # Auto-judge after execution
        engine = JudgeEngine(task, env, trajectory)
        judge_result = await engine.judge()
        await storage.update_run_judge(run_id, judge_result)

        # Update trajectory verdict
        trajectory.verdict = judge_result.verdict
        await storage.update_run_trajectory(run_id, trajectory)

        await _broadcast(run_id, WSMessage(type="judge", data=judge_result.model_dump()))
        await _broadcast(run_id, WSMessage(type="done", data={"verdict": judge_result.verdict, "total_steps": len(trajectory.trajectory)}))
    except Exception as e:
        import traceback
        traceback.print_exc()
        await storage.fail_run(run_id)
        await _broadcast(run_id, WSMessage(type="error", data={"message": str(e)}))


# ── Static Files ─────────────────────────────────────────────

static_dir = Path(__file__).parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
async def serve_index():
    index = static_dir / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return {"message": "Agentic Task Platform running. Static files not found."}


# ── Main ─────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=config.SERVER_PORT, reload=True)
