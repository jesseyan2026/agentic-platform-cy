# 训练模型方式总结

## 一、训练方法

| 方法 | 训练信号 | 解决什么问题 | 我们平台对应数据 |
|------|---------|------------|----------------|
| SFT（监督微调） | 正确轨迹 | 模型不会做 → 学会做 | verdict=PASS 的轨迹展平 |
| DPO（直接偏好优化） | 好坏偏好对 | 模型会做但选错路径 → 学会选对 | rollback 分支 vs 修正分支 |
| RLHF（强化学习+人类反馈） | 标量奖励 | 全局优化策略 | judge_score 作为 reward |
| PRM（过程奖励模型） | 逐步奖励 | 中间步骤纠偏 | reflect 标注做对/做错 |

典型流程：**SFT 先行 → DPO 对齐 → PRM 精修**，逐步提升。

## 二、训练实施方式

### 1. 开源框架

**大模型微调：**

| 框架 | 特点 | 适用场景 |
|------|------|---------|
| LLaMA-Factory | 零代码 Web UI，支持 LoRA/DPO/RLHF | 快速实验，非深度用户首选 |
| TRL (Transformer Reinforcement Learning) | HuggingFace 出品，SFT/DPO/PPO 全覆盖 | 生产级训练，需要精细控制 |
| Axolotl | 配置驱动，支持多种模型和方法 | 生产级微调 |
| Unsloth | 2x 加速，显存优化 | 显存受限场景 |
| DeepSpeed | 微软出品，分布式训练，ZeRO 优化 | 大规模全参数微调 |
| Megatron-LM | NVIDIA 出品，极致并行效率 | 超大规模预训练 |

**RL 训练：**

| 框架 | 特点 |
|------|------|
| TRL | 最主流，与 HuggingFace 无缝集成 |
| OpenRLHF | 分布式 RLHF，支持 Ray 集群 |
| verl | 字节开源，高性能 RL 训练框架 |

**Agent 专项：**

| 框架 | 特点 |
|------|------|
| AgentTuning | 清华开源，Agent 任务的 SFT+RLHF |
| ReAct | 推理+行动的联合训练范式 |

### 2. 云平台训练（免运维）

| 平台 | 说明 |
|------|------|
| AutoDL / 矩池云 | 国内 GPU 租赁，预装训练环境，按小时计费 |
| Modal / RunPod | 海外 Serverless GPU，代码一键提交 |
| Google Colab | 免费 GPU，适合小规模实验 |
| AWS SageMaker | 企业级，支持分布式 |
| 火山引擎 | 字节内部可用，MLaaS 一站式 |

### 3. API 微调服务（不训练）

| 服务 | 说明 |
|------|------|
| OpenAI Fine-tuning | 上传 JSONL 即可微调 GPT-4o-mini 等 |
| Together AI | 开源模型微调 API |
| Fireworks AI | LoRA 微调 API，几分钟完成 |

流程：上传数据 → 选模型 → 点按钮 → 拿到微调后的 API endpoint。

## 三、技术栈层级

```
PyTorch（底层张量计算、自动求导）
  ↓
Transformers（HuggingFace，模型加载、Trainer）
  ↓
TRL（SFTTrainer / DPOTrainer / PPOTrainer）
  或
LLaMA-Factory（配置化零代码，底层也是 TRL + PyTorch）
```

都是 PyTorch 在做计算，区别是上层封装程度不同。

## 四、按场景选择

| 场景 | 选择 |
|------|------|
| 学习理解原理 | 纯 PyTorch 自己写训练循环 |
| 实际项目训练 | TRL + Transformers |
| 不想写代码 | LLaMA-Factory |
| 数据量小 + 显存有限 | Unsloth + LoRA + 单卡 |
| 大规模 RLHF | OpenRLHF / verl + DeepSpeed + 多卡 |
| Agent 专项能力 | TRL + Agent 格式数据 + ReAct 范式 |
| 不想管基础设施 | OpenAI Fine-tuning API / AutoDL |

## 五、与我们平台的数据对接

```python
# SFT 数据 → TRL SFTTrainer / LLaMA-Factory
{"messages": [{"role": "user", "content": instruction}, {"role": "assistant", "content": trajectory}]}

# DPO 数据 → TRL DPOTrainer / LLaMA-Factory
{"prompt": instruction, "chosen": good_trace, "rejected": bad_trace}

# PRM 数据 → 自定义 Trainer
{"step": i, "reward": reflect_score}
```
