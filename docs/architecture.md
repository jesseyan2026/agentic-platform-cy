# Agentic Task 数据 + 环境生产平台：架构设计

## 整体架构（四层）

```
┌─────────────────────────────────────────────────────────┐
│                    4. Data Delivery                      │
│   轨迹清洗 → 质量评分 → 格式转换 → 版本交付              │
├─────────────────────────────────────────────────────────┤
│                    3. Judge Layer                        │
│   状态断言 │ LLM-as-Judge │ 人工审核队列                  │
├─────────────────────────────────────────────────────────┤
│                    2. Execution Engine                   │
│   Agent Loop(含反思自迭代) ↔ 环境沙箱 ↔ 观测捕获         │
├─────────────────────────────────────────────────────────┤
│                    1. Task & Env Definition              │
│   通用框架层 + 领域插件层 │ 需求澄清流程                   │
└─────────────────────────────────────────────────────────┘
```

数据流：**Task 定义 → 环境实例化 → Agent 执行（含反思自迭代） → Judge 判定 → 合格轨迹入库 → 交付**

---

## 第一层：Task & Environment Definition

### 1.1 通用框架 + 领域插件

Task Schema 分两层：领域无关的通用框架 + 可插拔的领域特化层。

```
┌─────────────────────────────────────────────┐
│  通用框架层（领域无关）                        │
│                                             │
│  • instruction: str                         │
│  • env_template: str (引用)                  │
│  • init_state: JSON (任意结构)               │
│  • success_criteria:                        │
│      - state_assertion (通用原语)            │
│      - process_constraint (通用原语)         │
│      - judge_prompt (通用原语)               │
│  • tools: ToolSpec[] (声明式注册)            │
└─────────────────────────────────────────────┘
         ↓ 继承 / 实例化
┌─────────────────────────────────────────────┐
│  领域插件层（按场景注册）                      │
│                                             │
│  办公自动化插件:                              │
│    criteria_types:                           │
│      - spreadsheet_cell_match                │
│      - spreadsheet_cell_format               │
│      - email_sent_match                      │
│    tools: gmail.*, sheets.*, docs.*          │
│                                             │
│  代码开发插件:                                │
│    criteria_types:                           │
│      - test_pass                             │
│      - file_exists_with_content              │
│      - git_branch_state                      │
│    tools: bash, editor, git.*                │
│                                             │
│  运维排障插件:                                │
│    criteria_types:                           │
│      - alert_cleared                         │
│      - service_healthy                       │
│      - log_error_resolved                    │
│    tools: ssh, k8s.*, log.query, monitor.*   │
└─────────────────────────────────────────────┘
```

框架只认三种通用原语：`state_assertion`（终态断言）、`process_constraint`（过程约束）、`judge_prompt`（语义判断提示）。具体断言类型由领域插件注册并实现校验逻辑。

以办公自动化场景为例，一个完整的 Task Schema 实例：

```yaml
task:
  id: "email-spreadsheet-001"
  category: "office_automation"
  plugin: "office_automation@v2"
  difficulty: 2
  estimated_steps: [4, 8]

  instruction: |
    邮件来自 finance@corp.com，要求将 Q3 各部门预算汇总到
    spreadsheet 的 Summary 表，黄色标记超预算部门。

  environment_spec:
    template: "gmail-sheets-v2"
    init_state:
      - inbox: { unread_emails: 1, content_file: "email_q3_budget.json" }
      - sheets: { file: "dept_budget_q3.xlsx", tabs: ["Raw", "Summary"] }

  success_criteria:
    - type: spreadsheet_cell_match       # 领域插件注册的断言类型
      target: "Summary!B2:B5"
      expected: [3200, 4100, 2900, 5600]
    - type: spreadsheet_cell_format
      target: "Summary!B4"
      format: { bg_color: "#FFFF00" }
    - type: no_unintended_mutations
      exclude: ["Summary!B2:B5", "Summary!C2:C5"]
```

### 1.2 需求澄清流程

客户的需求是模糊的，写断言的过程就是澄清需求的过程。不是让客户自己写断言，而是通过交互式流程逼需求收敛：

```
客户说需求（模糊）
      ↓
平台根据需求生成 task schema 草稿（含 instruction + 草拟的 success_criteria）
      ↓
草稿里必然有模糊点 → 平台主动抛出澄清问题
      ↓
客户回答 → 平台补全断言 → 再抛出新的模糊点
      ↓
往返几轮，断言收敛
```

举例——客户说："Agent 要读完邮件，把预算数据汇总到表格里。"

| 平台抛出的澄清问题 | 为什么断言写不下去 |
|---|---|
| "超预算部门"的阈值是多少？ | 不知道该断言哪个格子该标黄 |
| 汇总到 Summary 表的哪个区域？ | 不知道该断言哪些 cell 的值 |
| 邮件里如果有多个部门，是全部汇总还是只汇总特定部门？ | 不知道终态该有几行数据 |
| 标记超预算的方式是背景色还是文字加粗？ | 不知道该断言 bg_color 还是 font_weight |

客户逐一回答，断言逐步具体化。断言写不出来这件事本身就是信号——说明需求有歧义。如果一个维度怎么都写不出断言，说明该维度适合交给 LLM-as-Judge 而不是结构化断言——澄清的结果是**明确哪些维度可精确判定，哪些只能语义判定**。

### 1.3 环境模板系统

```
环境模板 = 基础镜像(Docker/VM)
         + 应用栈(浏览器+Office套件+邮件客户端+CLI工具)
         + 工具接口定义(每个应用暴露哪些操作API)
         + 状态注入脚本(往环境里放文件/邮件/数据)
```

按场景分层：

```
┌──────────────────────────────────────────────────────┐
│  L3  Full Desktop     虚拟桌面 + GUI 自动化   VM 级   │
├──────────────────────────────────────────────────────┤
│  L2  Headless App     Playwright 驱动 Web App  容器级 │
├──────────────────────────────────────────────────────┤
│  L1  API Mock         模拟 Gmail/Sheets API   进程级  │
└──────────────────────────────────────────────────────┘

  成本低 ←─────────────────────────────────────→ 成本高
  逼真度低 ←───────────────────────────────────→ 逼真度高
```

同一套 Task Schema 可跑在不同层级上，用环境模板的 `runtime: mock|headless|desktop` 控制。

### 1.4 任务来源与扩展

```
┌──────────┐     ┌──────────────┐     ┌──────────────┐
│ 种子任务  │────→│  变体生成     │────→│  组合拼接     │
│ 50-100条  │     │ LLM改写+参数化│     │ 短任务→长链   │
│ 人工编写   │     │ 替换部门/数字  │     │ difficulty↑  │
└──────────┘     └──────────────┘     └──────────────┘
                                            │
                                            ↓
                                    ┌──────────────┐
                                    │  真实日志反演  │
                                    │ 用户操作session│
                                    │ → 反向生成task │
                                    └──────────────┘
```

---

## 第二层：Execution Engine

### 2.1 Agent Loop（含反思自迭代）

Agent Loop 不是开环的线性执行，而是包含反思与自迭代的闭环：

```
┌──────────────────────────────────────────────────────────┐
│                  Agent Controller                         │
│                                                          │
│  instruction + env_snapshot ──→  LLM                     │
│         ↑                           │                    │
│         │                     action↓                    │
│    observation                 ┌─────────┐               │
│         ↑                      │  Tool   │               │
│         │                      │ Router  │               │
│         │                      └────┬────┘               │
│         │                           │                    │
│    ┌────┴───────────────────────────┘                    │
│    │                                                     │
│  Environment Sandbox                                     │
│  ┌─────────────────────────────────────┐                │
│  │  App Instance (container)            │                │
│  │  State Checkpoint Layer (可回滚)      │                │
│  └─────────────────────────────────────┘                │
│                                                          │
│  Observation Collector (sidecar)                         │
│  ┌────────────┬────────────┐                            │
│  │ Channel A  │ Channel B  │                            │
│  │ Structured │  Visual    │                            │
│  │ DOM/API    │ Screenshot │                            │
│  └────────────┴────────────┘                            │
│                                                          │
│  ┌─────────────────────────────────────────┐            │
│  │         Reflect Stage                    │            │
│  │                                         │            │
│  │  高风险操作后触发：                       │            │
│  │  写数据、发邮件、删文件、执行不可逆命令     │            │
│  │                                         │            │
│  │  检查：刚做的操作是否跟指令一致？           │            │
│  │     ├── 自信 → 继续                      │            │
│  │     └── 发现问题 → 回滚到 checkpoint      │            │
│  │                → 重新 think → 重新 act    │            │
│  └─────────────────────────────────────────┘            │
└──────────────────────────────────────────────────────────┘
```

单步执行流程：

```
原流程（线性）：observe → think → act

新流程（闭环）：observe → think → act → reflect
                                              │
                                              ├── 自信 → 继续
                                              └── 发现问题 → rollback to checkpoint → 重新 think
```

Reflect 不需要每步都触发，在**高风险操作后**（写数据、发邮件、删文件、执行不可逆命令）触发，检查操作是否跟指令一致。

### 2.2 线性轨迹 → 树形轨迹

有了反思和回滚，轨迹从线性数组变成带分支的有向图：

```
线性执行（无反思）：

  Step1 → Step2 → Step3 → Step4 → Done

树形执行（有反思）：

  Step1 → Step2 → Step3
                    │
                    ↓ observe: B4=2600，但邮件原文是 2900
                  Reflect: "Marketing 部门应该是 2900 不是 2600"
                    │
                    ↓ 决策：rollback to checkpoint_2
                  Step2'（修正）→ Step3' → Step4 → Done
```

Checkpoint 从"只读快照"升级为"可回滚锚点"：Agent 可以主动选择回滚到某个 checkpoint 重新执行，回滚产生一条新分支。

### 2.3 Observation 双通道

每一步同时记录两份观测，训练数据按需选用：

```
Agent 执行一步操作
        │
        ↓
┌───────────────────────────────────────────┐
│         Observation Collector              │
│                                           │
│   ┌─────────────────┬─────────────────┐   │
│   │   Channel A      │   Channel B     │   │
│   │   Structured     │   Visual        │   │
│   │                  │                 │   │
│   │ • API response   │ • Screenshot    │   │
│   │ • DOM snapshot   │   (PNG/JPEG)    │   │
│   │ • App state dump │ • 视觉布局信息   │   │
│   │                  │                 │   │
│   │ Token 开销: 低    │ Token 开销: 高   │   │
│   │ 信息密度: 高      │ 信息保真: 高     │   │
│   └─────────────────┴─────────────────┘   │
│                                           │
│   采集阶段：双通道全量记录                   │
│   加工阶段：按需裁剪交付                     │
└───────────────────────────────────────────┘
        │
        ↓
┌───────────────────────────────────────────┐
│         按训练目标选用                      │
│                                           │
│  ┌──────────────┐  → 只用 A               │
│  │ API/Function  │    JSON 足够，截图是噪声  │
│  │ Calling 模型  │                         │
│  └──────────────┘                         │
│  ┌──────────────┐  → 只用 B               │
│  │ GUI/Computer  │    需要像素布局          │
│  │ Use 模型      │    DOM 没用              │
│  └──────────────┘                         │
│  ┌──────────────┐  → A + B               │
│  │ 多模态混合    │    结构=推理锚点          │
│  │ 模型          │    视觉=空间感知          │
│  └──────────────┘                         │
│  ┌──────────────┐  → 只用 A               │
│  │ 蒸馏/小模型   │    截图 token 吃不起      │
│  └──────────────┘                         │
└───────────────────────────────────────────┘
```

### 2.4 执行模式

```
┌─────────────────┬──────────────────┬─────────────────────┐
│  Rollout        │  Exploration     │  Adversarial        │
│  大规模正例采集   │  偏好/负例采集    │  Hard Negative 采集  │
│                 │                  │                     │
│  并行跑 N 个task │  checkpoint处    │  注入干扰：           │
│  自动重试        │  分支走不同路径   │  • 意外弹窗          │
│  成功即收        │  采集正负对       │  • 模糊/缺失数据      │
│                 │                  │  • 权限不足          │
│  → SFT 数据     │  → DPO 数据      │  → 鲁棒性数据        │
├─────────────────┼──────────────────┼─────────────────────┤
│  Reflective     │  Human-in-the-Loop                    │
│  反思自迭代采集   │  高质量校准集                          │
│                 │  人类操作+录屏                         │
│  开启 reflect    │  → 反向解析为trace                     │
│  自然产生正负对   │                                      │
│                 │                                      │
│  → 含纠错过程的  │                                      │
│    SFT 数据     │                                      │
│  → 天然 DPO 对  │                                      │
│  → dense reward │                                      │
└─────────────────┴──────────────────┴─────────────────────┘
```

反思自迭代对数据生产的影响：

| 数据类型 | 无反思 | 有反思 |
|---------|-------|-------|
| SFT 正例 | 只有一次性走对的轨迹 | 包含"发现错误→修正→走通"的完整过程，模型学到纠错能力 |
| DPO 偏好对 | 只能靠 Exploration 在分支点人为分叉 | 自然产生：同一 checkpoint 的错误分支 vs 修正分支就是正负对 |
| 过程奖励 | 只有 step 级的稀疏信号 | reflect 阶段自带"这步做对了/做错了"的标注，是天然的 dense reward |

### 2.5 执行基础设施

```
Task Queue (Kafka)
      ↓
Scheduler (K8s Job Controller)
      ↓ 分配
Worker Pod
  ├── Agent Controller (Python process)
  ├── Environment Container (Docker-in-Docker / Kata)
  └── Observation Collector (sidecar)
        ↓
Trajectory Stream → Storage
```

关键指标：单 task 执行时长 < 3min，并发 500+ 实例，环境实例 < 30s 拉起。

---

## 第三层：Judge Layer

### 3.1 场景驱动的评判策略

评判方式不应该是固定管线，而应由任务特征决定。不同任务需要不同的评判组合：

- 纯结构化任务（数据搬运、格式转换）：断言就够了，上 LLM 反而引入不确定性
- 纯语义任务（写一封委婉的拒绝邮件）：断言覆盖不了，必须 LLM 来判
- 混合任务（读邮件→操作表格→回复邮件）：断言验表格 + LLM 验邮件措辞，各取所长
- 高 stakes 任务（财务审计、合规操作）：多评判器投票 + 人工兜底，单一信号不可靠

因此引入 **Judge Policy Engine**，根据 task 的 success_criteria 声明动态编排评判策略：

```
┌──────────────────────────────────────────────────────────┐
│                Judge Policy Engine                        │
│                                                          │
│  输入：task 的 success_criteria + task 分类标签            │
│  输出：评判执行计划                                        │
│                                                          │
│  ┌──────────────────────────────────────────────────┐   │
│  │  场景 A：strict_assertion（纯结构化任务）          │   │
│  │  如：数据搬运、格式转换                            │   │
│  │  执行：断言 only                                  │   │
│  │  理由：数值匹配是确定性的，LLM 反而可能出错        │   │
│  └──────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────┐   │
│  │  场景 B：llm_only（纯语义任务）                   │   │
│  │  如：写一封委婉的拒绝邮件                          │   │
│  │  执行：LLM-as-Judge only                          │   │
│  │  理由：没有结构化终态可以断言                      │   │
│  └──────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────┐   │
│  │  场景 C：hybrid（混合任务，最常见）                │   │
│  │  如：读邮件→操作表格→回复邮件                      │   │
│  │  执行：断言 + LLM 并行 → 结果聚合                 │   │
│  │  理由：各取所长，不是串行级联而是并行+聚合          │   │
│  └──────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────┐   │
│  │  场景 D：voting（高 stakes 任务）                 │   │
│  │  如：财务审计、合规操作                            │   │
│  │  执行：多评判器并行投票 + 人工兜底                  │   │
│  │  理由：单一信号不可靠，需要交叉验证                 │   │
│  └──────────────────────────────────────────────────┘   │
│                                                          │
│  Human Review Queue 在所有策略中作为兜底：                 │
│  自动评判矛盾、分数在临界区、或策略标记需人工确认时触发     │
└──────────────────────────────────────────────────────────┘
```

### 3.2 评判策略在 Task Schema 中的声明

success_criteria 不再只是断言列表，而是带评判策略声明的结构：

```yaml
success_criteria:
  judge_policy: "hybrid"    # strict_assertion | llm_only | hybrid | voting

  assertions:                # 结构化断言（场景 A/C/D 必填）
    - type: spreadsheet_cell_match
      target: "Summary!B2:B5"
      expected: [3200, 4100, 2900, 5600]
    - type: spreadsheet_cell_format
      target: "Summary!B4"
      format: { bg_color: "#FFFF00" }
    - type: no_unintended_mutations
      exclude: ["Summary!B2:B5", "Summary!C2:C5"]

  semantic_checks:           # 语义判断（场景 B/C/D 必填）
    - aspect: "email_tone"
      prompt: "回复邮件是否专业且委婉"
      threshold: 4.0

  voting_config:             # 场景 D 专属
    quorum: 3
    agreement_threshold: 0.8
    include_human: true
```

### 3.3 评判器组件

每种评判策略由以下可组合的评判器组件构成：

```
┌─────────────────────────────────────────────────────────┐
│                   Judge Components                       │
│                                                         │
│  ┌─────────────────────────────────────────────────┐   │
│  │  ① State Diff Checker（确定性）                  │   │
│  │  对比 init_state vs 当前环境状态                  │   │
│  │  执行 assertions 中的结构化断言                   │   │
│  │  输出：PASS / FAIL / PARTIAL + diff 详情         │   │
│  └─────────────────────────────────────────────────┘   │
│                                                         │
│  ┌─────────────────────────────────────────────────┐   │
│  │  ② Process Validator（过程约束）                 │   │
│  │  检查是否走了不该走的路径                         │   │
│  │  例：不该删的行没删、不该发的邮件没发              │   │
│  │  输出：VIOLATION_LIST                            │   │
│  └─────────────────────────────────────────────────┘   │
│                                                         │
│  ┌─────────────────────────────────────────────────┐   │
│  │  ③ LLM-as-Judge（语义判断）                      │   │
│  │  执行 semantic_checks 中的语义判定                │   │
│  │  输入：instruction + action_trace + state_summary │   │
│  │  输出：1-5 分 + 判定理由                          │   │
│  └─────────────────────────────────────────────────┘   │
│                                                         │
│  ┌─────────────────────────────────────────────────┐   │
│  │  ④ Human Review Queue（兜底）                    │   │
│  │  自动评判矛盾、分数在临界区时触发                  │   │
│  └─────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────┘
```

### 3.4 策略执行流程

不同策略的评判器编排方式不同：

```
strict_assertion:  ① → 结束
llm_only:          ③ → 结束
hybrid:            ① + ③ 并行 → 结果聚合 → 冲突时升级到 ④
voting:            多实例 ①/②/③ 并行投票 → 达成一致则结束 → 否则升级到 ④
```

hybrid 策略的聚合逻辑：

```
┌──────────────────┐     ┌──────────────────┐
│  State Diff 结果  │     │  LLM Judge 结果   │
│  PASS / FAIL     │     │  1-5 分           │
└────────┬─────────┘     └────────┬─────────┘
         │                        │
         ↓                        ↓
    ┌─────────────────────────────────────┐
    │          Result Aggregator           │
    │                                     │
    │  全部 PASS + LLM ≥ threshold        │
    │    → PASS                           │
    │                                     │
    │  任一 FAIL                           │
    │    → FAIL（以断言结果为准）           │
    │                                     │
    │  断言 PASS 但 LLM < threshold       │
    │    → PARTIAL → 升级到人工审核        │
    │                                     │
    │  断言和 LLM 结果矛盾                 │
    │    → CONFLICT → 升级到人工审核        │
    └─────────────────────────────────────┘
```

### 3.5 判定结果标注

```json
{
  "task_id": "email-spreadsheet-001",
  "trajectory_id": "traj_7f3a",
  "verdict": "PASS",
  "judge_policy": "hybrid",
  "assertion_results": [
    {"criterion": "spreadsheet_cell_match", "passed": true, "detail": "..."},
    {"criterion": "spreadsheet_cell_format", "passed": true, "detail": "..."},
    {"criterion": "no_unintended_mutations", "passed": true, "detail": "..."}
  ],
  "semantic_results": [
    {"aspect": "email_tone", "score": 4.5, "reason": "措辞专业且委婉"}
  ],
  "aggregation": "all_pass",
  "process_score": 0.95,
  "human_review": null,
  "total_steps": 6,
  "total_tokens": 4820
}
```

---

## 第四层：Data Delivery

### 4.1 轨迹数据 Schema

树形轨迹，支持反思回滚的分支结构：

```json
{
  "task_id": "email-spreadsheet-001",
  "trajectory_id": "traj_7f3a",
  "verdict": "PASS",
  "trajectory": [
    {
      "step": 1,
      "thought": "需要先读取邮件内容...",
      "action": {"tool": "gmail.read", "params": {"msg_id": "msg_123"}},
      "observation": {
        "structured": {
          "from": "finance@corp.com",
          "subject": "Q3 Budget Summary Request",
          "body": "..."
        },
        "screenshot": "obs_001.png"
      },
      "checkpoint_ref": "cp_001",
      "reflect": null
    },
    {
      "step": 3,
      "thought": "将 Marketing 部门的 2600 填入 B4",
      "action": {"tool": "sheets.write_cell", "params": {"cell": "B4", "value": 2600}},
      "observation": {
        "structured": {"cell": "B4", "value": 2600, "status": "OK"},
        "screenshot": "obs_003.png"
      },
      "checkpoint_ref": "cp_003",
      "reflect": {
        "triggered": true,
        "reason": "邮件原文说 Marketing 预算是 2900，不是 2600",
        "decision": "rollback",
        "rollback_to": "cp_002"
      }
    }
  ],
  "branches": [
    {
      "from_checkpoint": "cp_002",
      "branch_id": "br_1",
      "is_main": true,
      "steps": [
        {"step": "2'", "thought": "Marketing 是 2900，重新填写...", "action": {...}, "reflect": null}
      ]
    },
    {
      "from_checkpoint": "cp_002",
      "branch_id": "br_0",
      "is_main": false,
      "abandoned_reason": "reflect_rollback: wrong_value",
      "steps": [
        {"step": 2, "thought": "填入 2600...", "action": {...}, "reflect": {"triggered": true, "reason": "...", "decision": "rollback", "rollback_to": "cp_002"}}
      ]
    }
  ],
  "metadata": {
    "model": "customer-model-v2",
    "env_runtime": "headless",
    "total_steps": 6,
    "reflect_count": 1,
    "success_criteria_version": "v3"
  }
}
```

### 4.2 数据加工管线

```
Raw Trajectories（树形）
      ↓
Filter (verdict=PASS, process_score>0.8, no_violations)
      ↓
Deduplicate（语义去重，避免同模式过度重复）
      ↓
Tree Flatten / Branch Select
  ├── SFT 正例：展平为最终成功路径（丢弃被 rollback 的分支）
  ├── SFT 纠错：保留含 reflect 的完整路径（含错误→发现→修正）
  ├── DPO 偏好对：同一 checkpoint 的修正分支 vs 被放弃分支 = 天然 chosen/rejected
  └── Process Reward：reflect 阶段的"做对/做错"标注 = dense reward 信号
      ↓
Format Convert
  ├── SFT:  instruction → trajectory（thought+action+reflect 序列）
  ├── DPO:  branch_point → (chosen_trace, rejected_trace)
  ├── RL:   task + env → rollout → reward=judge_score + reflect_signal
  └── Custom: 客户自定义格式适配
      ↓
Quality Score（综合: step_efficiency × task_completion × process_score × reflect_recovery_rate）
      ↓
Versioned Dataset Release
```

### 4.3 交付物

```
┌──────────────────────────┬───────────────────────────────┬──────────────┐
│ 交付物                    │ 内容                          │ 格式         │
├──────────────────────────┼───────────────────────────────┼──────────────┤
│ Task Suite               │ 全部 task schema + 环境模板    │ YAML + Docker│
│ Trajectory Dataset       │ 过滤后的合格轨迹（含树形分支）  │ JSONL/Parquet│
│ Env Reproducibility Kit  │ 可本地复跑的 docker-compose    │ Git Repo     │
│ Evaluation Harness       │ 自动评测脚本 + benchmark       │ Python Pkg   │
│ Quality Report           │ 覆盖度、难度分布、通过率        │ HTML         │
└──────────────────────────┴───────────────────────────────┴──────────────┘
```

---

## 各层设计思想与痛点解决

### 第一层：Task & Environment Definition

**主要思想：把"模糊的真实任务"变成"可机器执行的规格"。**

客户说"读懂邮件、操作表格、产出结果"——这是自然语言描述，机器跑不了。这层做的事：把一句人话拆成三样东西——指令(instruction)、环境长什么样(init_state)、怎么算做对了(success_criteria)。

**解决的核心痛点：需求模糊。** 通过交互式澄清流程，逼着 success_criteria 从草稿收敛到结构化断言，写断言写不下去的地方就是需求有歧义的地方。通用框架 + 领域插件的设计让同一套机制跨场景复用，避免每个场景从头造轮子。

### 第二层：Execution Engine

**主要思想：让 Agent 在可观测、可回滚、可反思的沙箱里跑，而不是在黑盒里跑。**

传统做法是调 API、拿返回，没有中间过程。但 agentic 任务的价值在过程里——走了几步、哪步走偏了、在哪分叉了、能不能自己纠回来。所以三个关键设计：checkpoint 让每步可回溯，双通道观测让每步可看，reflect 让每步可纠错。

**解决的核心痛点：训练数据缺过程信号。** Checkpoint 解决了 DPO 数据的来源——在分支点分叉，正负对就有了。Reflect 解决了纠错能力的数据来源——"发现错误→修正→走通"的完整过程是 SFT 的优质样本。环境分层（mock/headless/desktop）解决成本和保真度的矛盾。

### 第三层：Judge Layer

**主要思想：评判方式按场景编排，而不是固定管线。**

Agentic 任务不是输出文本跟标签匹配——Agent 可能说了正确的话但没做对事（silent failure），也可能输出不漂亮但操作全对。评判的正确性必须锚定在环境状态上。但评判方式不应该一刀切——纯结构化任务上 LLM 反而引入不确定性，纯语义任务上断言覆盖不了，混合任务需要断言和 LLM 各取所长。

**解决的核心痛点：agentic 任务的 ground truth 不是标签，是环境终态；且不同任务需要不同的评判组合。** Judge Policy Engine 根据任务特征动态编排评判策略——场景决定评判器组合，而不是固定级联。断言判不了的维度交给 LLM，两者冲突时升级人工，高 stakes 场景多评判器投票交叉验证。

### 第四层：Data Delivery

**主要思想：交付的不是静态数据集，而是可持续运转的数据管线。**

客户需求会变、模型版本会迭代、新场景会出现。所以数据加工是参数化的——同一个 raw trajectory，按不同 format_spec 裁剪，产出 SFT、DPO、RL reward 等多种信号。树形轨迹天然产出偏好对和 dense reward，不用额外采。

**解决的核心痛点：数据生产的不可复用性。** 一次采集、多次加工，一份 raw trajectory 服务多种训练范式。Task Suite + Env Reproducibility Kit 的交付让客户能本地复跑、自己扩展，降低切换成本和信任门槛。

---

## 关键设计决策

```
┌──────────────────────────────┬────────────────────────┬──────────────────────────────────┐
│ 决策                          │ 选择                    │ 理由                              │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ 评判以环境状态为准            │ 结构化断言优先          │ agentic价值在"做对事"而非"说对话"   │
│ 而非输出文本                  │                        │ 文本评判会漏掉 silent failure      │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ 环境分三层                    │ mock/headless/desktop  │ 成本与保真度可调                   │
│                              │                        │ 早期大规模采数据，后期校准          │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ 每步做 checkpoint            │ 支持回滚+DPO+反思       │ 偏好数据是提升 agentic 能力的关键   │
│                              │                        │ checkpoint 提供分支点采正负对       │
│                              │                        │ 同时是 reflect 回滚的锚点          │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ Agent Loop 含反思自迭代       │ observe→think→act      │ 真实场景中纠错是核心能力            │
│                              │ →reflect→可回滚        │ 反思自然产出偏好对和 dense reward   │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ 任务定义和执行环境解耦         │ 同一 task 可跑不同      │ 防止模型过拟合某个 runtime          │
│                              │ runtime                │ 的 artifact                       │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ Task Schema 通用+插件        │ 领域无关框架            │ 跨场景复用，避免每个场景从头造轮子   │
│                              │ + 领域特化插件          │ 新场景只需注册插件                  │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ 评判策略按场景编排            │ Judge Policy Engine    │ 不同任务需要不同评判器组合          │
│                              │ 动态选择评判策略        │ 纯结构化不上LLM，纯语义不上断言     │
│                              │                        │ 混合任务并行+聚合                   │
├──────────────────────────────┼────────────────────────┼──────────────────────────────────┤
│ 需求澄清交互式               │ 断言写不下去=需求有歧义 │ 把模糊需求逼到精确可验证             │
│                              │ → 抛问题→客户答→收敛    │ 同时明确哪些可断言哪些只能语义判    │
└──────────────────────────────┴────────────────────────┴──────────────────────────────────┘
```

---

## 核心理念

把 agentic 任务的"正确性"从文本空间映射到环境状态空间——

- 用**场景驱动的评判策略**按任务特征编排评判器组合，而不是固定管线
- 用**结构化断言**做确定性评判的锚点
- 用**交互式澄清**把模糊需求逼到精确可验证
- 用**通用框架+领域插件**实现跨场景复用
- 用**环境快照+反思回滚**做偏好数据的分支点和纠错能力的训练源
- 用**分层 runtime** 做成本与保真度的调节阀

客户拿到的不是一个静态数据集，而是一条可持续生产、可本地复跑、可格式适配的数据管线。
