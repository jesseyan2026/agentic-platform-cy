from __future__ import annotations
import json
import aiosqlite
import os
from datetime import datetime, timezone
from schemas import TaskConfig, Trajectory, JudgeResult, RunInfo

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "agentic_platform.db")


async def get_db() -> aiosqlite.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    return db


async def init_db():
    db = await get_db()
    await db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            config_json TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            agent_mode TEXT DEFAULT 'scripted',
            trajectory_json TEXT,
            judge_result_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (task_id) REFERENCES tasks(task_id)
        );
    """)
    await db.commit()
    await db.close()


async def save_task(task: TaskConfig):
    db = await get_db()
    await db.execute(
        "INSERT OR REPLACE INTO tasks (task_id, config_json) VALUES (?, ?)",
        (task.id, task.model_dump_json()),
    )
    await db.commit()
    await db.close()


async def load_task(task_id: str) -> TaskConfig | None:
    db = await get_db()
    row = await db.execute_fetchall("SELECT config_json FROM tasks WHERE task_id = ?", (task_id,))
    await db.close()
    if row:
        return TaskConfig.model_validate_json(row[0][0])
    return None


async def list_tasks() -> list[TaskConfig]:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT config_json FROM tasks ORDER BY created_at DESC")
    await db.close()
    return [TaskConfig.model_validate_json(r[0]) for r in rows]


async def create_run(run_id: str, task_id: str, agent_mode: str) -> RunInfo:
    db = await get_db()
    now = datetime.now(timezone.utc).isoformat()
    await db.execute(
        "INSERT INTO runs (run_id, task_id, status, agent_mode, created_at) VALUES (?, ?, 'running', ?, ?)",
        (run_id, task_id, agent_mode, now),
    )
    await db.commit()
    await db.close()
    return RunInfo(run_id=run_id, task_id=task_id, status="running", agent_mode=agent_mode, created_at=now)


async def update_run_trajectory(run_id: str, trajectory: Trajectory):
    db = await get_db()
    await db.execute(
        "UPDATE runs SET trajectory_json = ?, status = 'completed' WHERE run_id = ?",
        (trajectory.model_dump_json(), run_id),
    )
    await db.commit()
    await db.close()


async def update_run_judge(run_id: str, judge_result: JudgeResult):
    db = await get_db()
    status = "completed" if judge_result.verdict in ("PASS", "PARTIAL") else "completed"
    await db.execute(
        "UPDATE runs SET judge_result_json = ? WHERE run_id = ?",
        (judge_result.model_dump_json(), run_id),
    )
    await db.commit()
    await db.close()


async def fail_run(run_id: str):
    db = await get_db()
    await db.execute("UPDATE runs SET status = 'failed' WHERE run_id = ?", (run_id,))
    await db.commit()
    await db.close()


async def get_run(run_id: str) -> RunInfo | None:
    db = await get_db()
    row = await db.execute_fetchall(
        "SELECT run_id, task_id, status, agent_mode, created_at, trajectory_json, judge_result_json FROM runs WHERE run_id = ?",
        (run_id,),
    )
    await db.close()
    if not row:
        return None
    r = row[0]
    trajectory = None
    verdict = "PENDING"
    step_count = 0
    if r[5]:
        traj = Trajectory.model_validate_json(r[5])
        step_count = len(traj.trajectory)
        verdict = traj.verdict
    if r[6]:
        jr = JudgeResult.model_validate_json(r[6])
        verdict = jr.verdict
    return RunInfo(
        run_id=r[0], task_id=r[1], status=r[2], agent_mode=r[3],
        created_at=r[4], step_count=step_count, verdict=verdict,
    )


async def list_runs() -> list[RunInfo]:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT run_id, task_id, status, agent_mode, created_at, trajectory_json, judge_result_json FROM runs ORDER BY created_at DESC"
    )
    await db.close()
    results = []
    for r in rows:
        step_count = 0
        verdict = "PENDING"
        if r[5]:
            traj = Trajectory.model_validate_json(r[5])
            step_count = len(traj.trajectory)
            verdict = traj.verdict
        if r[6]:
            jr = JudgeResult.model_validate_json(r[6])
            verdict = jr.verdict
        results.append(RunInfo(run_id=r[0], task_id=r[1], status=r[2], agent_mode=r[3], created_at=r[4], step_count=step_count, verdict=verdict))
    return results


async def get_run_trajectory(run_id: str) -> Trajectory | None:
    db = await get_db()
    row = await db.execute_fetchall("SELECT trajectory_json FROM runs WHERE run_id = ?", (run_id,))
    await db.close()
    if row and row[0][0]:
        return Trajectory.model_validate_json(row[0][0])
    return None


async def get_run_judge(run_id: str) -> JudgeResult | None:
    db = await get_db()
    row = await db.execute_fetchall("SELECT judge_result_json FROM runs WHERE run_id = ?", (run_id,))
    await db.close()
    if row and row[0][0]:
        return JudgeResult.model_validate_json(row[0][0])
    return None
