# Agentic Task Platform 使用说明

## 简介

Agentic Task Platform 是一个多步骤 Agentic 任务的数据与环境生产平台的最小实现。支持任务定义、Agent 执行（含反思自迭代）、场景驱动的评判策略、以及轨迹数据导出。

## 快速启动

```bash
cd agentic-platform
pip install -r requirements.txt
python main.py
```

浏览器打开 `http://localhost:8000` 即可使用。

## 配置

所有配置通过环境变量读取，不硬编码任何密钥：

| 环境变量 | 说明 | 默认值 |
|---------|------|-------|
| `LLM_API_KEY` | LLM API 密钥（使用 LLM 模式时必须设置） | 空 |
| `LLM_BASE_URL` | LLM API 地址 | `https://api.openai.com/v1` |
| `LLM_MODEL` | 模型名称 | `gpt-4o-mini` |
| `AGENT_MODE` | 默认 Agent 模式 | `scripted` |
| `SERVER_PORT` | 服务端口 | `8000` |
| `MAX_STEPS` | 最大执行步数 | `20` |

设置 LLM 密钥示例：

```bash
export LLM_API_KEY="sk-your-key-here"
export LLM_BASE_URL="https://api.openai.com/v1"
python main.py
```

## 两种 Agent 模式

### 脚本模式（Scripted）
- 无需 LLM API Key，开箱即用
- 按预置脚本执行，包含一次「写错值 → 反思发现 → 回滚修正」的演示
- 适合体验完整流程和验证评判逻辑

### LLM 模式
- 需要设置 `LLM_API_KEY` 环境变量
- Agent 由 LLM 实时决策每一步操作
- 高风险操作（写入、删除）后自动触发反思（Reflect），发现错误可回滚
- 适合测试真实 Agent 能力

## 三个示例任务

| 任务 ID | 场景 | 评判策略 | 预期结果（无 LLM Key） |
|---------|------|---------|----------------------|
| `email-spreadsheet-assertion` | 读邮件 → 操作表格 → 标黄超预算部门 | `strict_assertion`（纯断言） | **通过** - 10个断言全部匹配 |
| `email-spreadsheet-001` | 同上 | `hybrid`（混合：断言+语义） | **部分通过** - 断言全过，语义检查无 Key 给0分 |
| `email-reply-001` | 读邮件 → 确认收到 | `llm_only`（纯语义） | **失败** - 无 Key 无法执行语义评判 |

**推荐先跑 `email-spreadsheet-assertion`，无需 LLM Key 即可看到完整的 通过 流程。**

## 操作步骤

1. 左侧选择任务（点击任务卡片）
2. 选择 Agent 模式（脚本模式 / LLM 模式）
3. 点击「执行任务」
4. 右侧实时查看每一步的：思考 → 操作 → 观测 → 反思
5. 执行完成后自动评判，切换到「评判结果」Tab 查看
6. 切换到「环境状态」Tab 查看表格和邮件内容
7. 切换到「数据导出」Tab 导出轨迹数据

## 四种评判策略

| 策略 | 说明 | 适用场景 |
|------|------|---------|
| `strict_assertion` 纯断言 | 只跑结构化断言（数值匹配、格式校验、无意外修改） | 数据搬运、格式转换等确定性任务 |
| `llm_only` 纯语义 | 只用 LLM 评判语义质量 | 邮件措辞、文本生成等无法断言的任务 |
| `hybrid` 混合 | 断言+LLM 并行执行，结果聚合 | 最常见：操作类+语义类混合任务 |
| `voting` 投票 | 多评判器并行投票，多数决 | 高 stakes 场景（财务、合规） |

## 反思与回滚

Agent 执行过程中，高风险操作（写入数据、设置格式等）后会触发反思（Reflect）：
- **继续**：反思确认操作正确，继续下一步
- **回滚**：反思发现操作有误，恢复到上一个检查点，重新执行

在脚本模式的 `email-spreadsheet-*` 任务中，第8步会故意写入错误值（Marketing 支出写成 2600），反思发现后回滚并修正为 2900，演示完整的纠错流程。

## 数据导出格式

| 格式 | 说明 |
|------|------|
| 完整轨迹 | 包含所有步骤、分支、反思、观测的完整 JSON |
| SFT 格式 | 展平为最终成功路径：instruction → thought+action 序列 |
| DPO 格式 | 从分支点提取偏好对：chosen（修正路径） vs rejected（被放弃路径） |

## 项目结构

```
agentic-platform/
├── main.py           # FastAPI 入口 + REST API + WebSocket
├── config.py         # 配置管理（从环境变量读取）
├── schemas.py        # Pydantic 数据模型
├── environment.py    # Mock 环境（邮件+表格+快照+回滚）
├── agent.py          # Agent 控制器（脚本模式 + LLM 模式）
├── judge.py          # Judge Policy Engine（4种评判策略）
├── storage.py        # SQLite 持久化存储
├── tasks/            # 任务 YAML 定义
├── static/           # Web UI（HTML/CSS/JS）
└── test_platform.py  # 单元测试
```

## 运行测试

```bash
python test_platform.py
```

## 安全说明

- 所有密钥通过环境变量传入，代码中不硬编码任何 API Key
- `.gitignore` 已排除 `data/`、`.env`、`*.db`
- API 端点无鉴权，仅用于本地演示，请勿暴露到公网
