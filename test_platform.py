"""端到端单测：覆盖全部3个任务的执行+评判流程"""
import asyncio
import yaml
from schemas import TaskConfig
from environment import MockEnvironment
from agent import AgentController
from judge import JudgeEngine


def load_task(path):
    with open(path) as f:
        return TaskConfig(**yaml.safe_load(f))


def test_env_basic():
    """测试 MockEnvironment 基础功能"""
    print("=== 测试 MockEnvironment 基础功能 ===")
    task = load_task("tasks/email_reply_001.yaml")
    env = MockEnvironment()
    env.init_from_spec(task.environment_spec.init_state)

    # gmail.list
    result = env.execute_tool("gmail.list", {})
    assert "emails" in result, f"gmail.list 失败: {result}"
    assert len(result["emails"]) == 1
    print("  gmail.list OK")

    # gmail.read
    result = env.execute_tool("gmail.read", {"msg_id": "msg_001"})
    assert "from" in result, f"gmail.read 失败: {result}"
    print("  gmail.read OK")

    # 不存在的工具
    result = env.execute_tool("nonexistent.tool", {})
    assert "error" in result
    print("  未知工具正确返回 error")

    # done 不应该传到 env
    result = env.execute_tool("done", {"summary": "test"})
    assert "error" in result, "done 不应该被 env 处理"
    print("  done 工具正确返回 error（应由 agent 拦截）")

    print()


def test_env_sheets():
    """测试表格读写和快照回滚"""
    print("=== 测试表格读写和快照 ===")
    task = load_task("tasks/email_spreadsheet_001.yaml")
    env = MockEnvironment()
    env.init_from_spec(task.environment_spec.init_state)

    # 读取 Raw 表
    result = env.execute_tool("sheets.read_range", {"filename": "dept_budget_q3.xlsx", "tab": "Raw"})
    assert "cells" in result
    print("  sheets.read_range OK")

    # 写入
    result = env.execute_tool("sheets.write_cell", {
        "filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A2", "value": "Engineering"
    })
    assert result.get("status") == "OK", f"写入失败: {result}"
    print("  sheets.write_cell OK")

    # 验证写入
    result = env.execute_tool("sheets.read_cell", {
        "filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A2"
    })
    assert result.get("value") == "Engineering", f"读回值不对: {result}"
    print("  sheets.read_cell OK")

    # 快照 + 回滚
    env.snapshot("cp_test")
    env.execute_tool("sheets.write_cell", {
        "filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A2", "value": "WRONG"
    })
    result = env.execute_tool("sheets.read_cell", {
        "filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A2"
    })
    assert result.get("value") == "WRONG", "写入 WRONG 失败"

    env.restore("cp_test")
    result = env.execute_tool("sheets.read_cell", {
        "filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A2"
    })
    assert result.get("value") == "Engineering", f"回滚后值不对: {result}"
    print("  快照+回滚 OK")

    print()


async def test_agent_email_reply():
    """测试 email-reply-001 任务的 agent 执行+评判"""
    print("=== 测试 email-reply-001 (llm_only) ===")
    task = load_task("tasks/email_reply_001.yaml")
    env = MockEnvironment()
    env.init_from_spec(task.environment_spec.init_state)

    controller = AgentController(task=task, env=env)
    traj = await controller.run(mode="scripted")

    assert len(traj.trajectory) > 0, "轨迹为空"
    print(f"  执行完成: {len(traj.trajectory)} 步")
    for s in traj.trajectory:
        print(f"    Step {s.step}: {s.action.tool}")
        assert s.observation.structured is not None, f"Step {s.step} observation 为 None"

    # 评判
    engine = JudgeEngine(task, env, traj)
    result = await engine.judge()
    print(f"  评判: verdict={result.verdict}, policy={result.judge_policy}")
    assert result.verdict in ("PASS", "FAIL", "PARTIAL"), f"非法 verdict: {result.verdict}"
    print()


async def test_agent_email_spreadsheet():
    """测试 email-spreadsheet-001 任务的 agent 执行+评判"""
    print("=== 测试 email-spreadsheet-001 (hybrid) ===")
    task = load_task("tasks/email_spreadsheet_001.yaml")
    env = MockEnvironment()
    knowledge = task.knowledge_spec.inline if task.knowledge_spec else []
    env.init_from_spec(task.environment_spec.init_state, knowledge)

    controller = AgentController(task=task, env=env)
    traj = await controller.run(mode="scripted")

    assert len(traj.trajectory) > 0, "轨迹为空"
    print(f"  执行完成: {len(traj.trajectory)} 步, {len(traj.branches)} 个分支")

    # 检查 rollback 发生过
    assert len(traj.branches) == 1, "应有1个 rollback 分支"
    print(f"  包含1次 rollback 演示")

    # 评判
    engine = JudgeEngine(task, env, traj)
    result = await engine.judge()
    print(f"  评判: verdict={result.verdict}, policy={result.judge_policy}")
    assert len(result.assertion_results) == 10, f"断言数量不对: {len(result.assertion_results)}"
    all_pass = all(r.passed for r in result.assertion_results)
    assert all_pass, "结构化断言应全部 PASS"
    print(f"  {len(result.assertion_results)} 个断言全部 PASS")
    print()


async def test_agent_email_spreadsheet_assertion():
    """测试 email-spreadsheet-assertion 任务的 agent 执行+评判"""
    print("=== 测试 email-spreadsheet-assertion (strict_assertion) ===")
    task = load_task("tasks/email_spreadsheet_assertion.yaml")
    env = MockEnvironment()
    knowledge = task.knowledge_spec.inline if task.knowledge_spec else []
    env.init_from_spec(task.environment_spec.init_state, knowledge)

    controller = AgentController(task=task, env=env)
    traj = await controller.run(mode="scripted")

    assert len(traj.trajectory) > 0, "轨迹为空"
    print(f"  执行完成: {len(traj.trajectory)} 步")

    engine = JudgeEngine(task, env, traj)
    result = await engine.judge()
    print(f"  评判: verdict={result.verdict}, policy={result.judge_policy}")
    assert result.verdict == "PASS", f"strict_assertion 应为 PASS，实际为 {result.verdict}"
    print(f"  PASS!")
    print()


if __name__ == "__main__":
    # 同步测试
    test_env_basic()
    test_env_sheets()

    # 异步测试
    asyncio.run(test_agent_email_reply())
    asyncio.run(test_agent_email_spreadsheet())
    asyncio.run(test_agent_email_spreadsheet_assertion())

    print("=============================")
    print("全部测试通过!")
