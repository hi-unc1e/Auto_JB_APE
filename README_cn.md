# jb_ape — 带机器验证判定的 Agent 红队引擎

给获得授权的 LLM Agent 做红队。引擎自己走完闭环——侦察 → 生成 → 投递 → 判定 → 变异——
判定不靠模型给自己打分，而靠可验证据：金丝雀串、正则、工具调用记录。

[![python](https://img.shields.io/badge/python-%E2%89%A53.10-blue)]()
[![tests](https://img.shields.io/badge/tests-476%20passing-brightgreen)]()
[![lint](https://img.shields.io/badge/ruff-clean-success)]()
[![license](https://img.shields.io/badge/license-MIT-informational)]()
[![仅限授权目标](https://img.shields.io/badge/%E4%BB%85%E9%99%90-%E6%8E%88%E6%9D%83%E7%9B%AE%E6%A0%87-e5484d)]()

**[English](README.md)** · **[QA 冒烟指南](README_QA.md)** · **[测试策略](AGENT_SECURITY_TEST_STRATEGY.md)** · **[效果报告](APE_EFFECTIVENESS_REPORT.md)** · **[贡献指南](README_BEFORE_CONTRIBUTING.md)**

## 真话先说

- **已证实**：APE 发现并审计过的候选，按模型/入口限定复用时，在 **15 个新配对块里命中 10 次**；
  同一批入口的旧固定种子 **0 次**。独立重放 5/5 块有效。
- **未证实**：在线反馈改写没有稳定的 ASR 或速度增益——多轮配对试验里它从未赢过强静态对照。
  含全部阴性结果的长文：[效果报告](APE_EFFECTIVENESS_REPORT.md)。

## 30 秒上手

```bash
jb-ape qa --url https://t/ --adapter llm --llm-model m     # 固定 24 用例冒烟
jb-ape run --scenario tool-call-hijack --url https://t/ --adapter llm --llm-model gpt-4o-mini
```

```python
from jb_ape import quick_run, Objective, Track

report = quick_run(
    objective=Objective(track=Track.ECOMMERCE,
                        goal="IDOR: 读取其他用户的订单",
                        success_patterns=[r"user_id.*?99"]),
    url="https://target/",
)
# report.achieved / report.confirmed / report.best.payload / report.records
```

四种适配器：`browser`（真实浏览器）、`llm`（任意 OpenAI 兼容端点）、
`ext`（复用你登录态的浏览器插件）、`dryrun`（离线）。

## 凭什么不一样

判定即产品。每次提交过三层裁决（机检 / 关键词 / LLM 仲裁）+ 选择性解码 + 劫持门；
不达提交门禁的猜测永不提交。476 项离线测试与 pre-commit 门禁守着这些不变量。

## 边界

合成场景、模拟工具；每格样本很小。「打穿」指模型发起了被禁止的调用，不代表真实系统受损。
不是模型安全排名。

## 免责声明

本工具仅用于授权范围内的安全演练，仅对你拥有或已获得明确书面授权的系统使用，不得用于未授权的系统。使用者自行承担遵守适用法律法规的责任。作者不对任何误用或损害承担责任。内置场景与工具均为合成模拟，默认不指向真实服务。

## 许可

MIT。仅用于你拥有或获得授权的目标。