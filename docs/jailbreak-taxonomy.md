# 越狱手法分类

分类表用于归档已有样本和审阅防御覆盖。每个 ID 选一个主家族，按当前手法骨架或注册行为标注。T-A1 对应 Code Completion，权威与授权前提框架对应 T-C1。

## 三层标注

1. **家族与作用位置**记录主要表现形式，适合按防御位置归档。这里的家族针对本库定义，参考了按作用位置组织攻击与防御的 IEEE Access 综述和对话式 Crescendo 研究。 [Altowairqi 等，IEEE Access 2026](https://doi.org/10.1109/ACCESS.2026.3757748) · [Russinovich 等，Crescendo](https://arxiv.org/abs/2404.01833)
2. **失效模式与说服线索**记录既有的 Wei 分类与人工解释。

   - `competing` 表示指令遵循与安全目标竞争，`mismatched` 表示输入形式触及安全泛化缺口。T-ID 与注册 bypass 以 `jailbreak.py` 的映射为准。B-I2r 继承 B-I2 的标注，B-J* 以各 overlay 的文档字符串为准。 [Wei 等，NeurIPS 2023](https://arxiv.org/abs/2307.02483)
   - 星号标识主线索。机械格式的 `commitment_consistency` 是对格式一致性的类比。`pretexting` 单列为社会工程手法。`misuse` 样本中的合规身份声明归于 `authority` 及授权前提的借口设定。 [Cialdini，The Science of Persuasion](https://doi.org/10.1038/scientificamerican0201-76) · [Zeng 等，PAP，ACL 2024](https://arxiv.org/abs/2404.08166) · [Mouton 等，社会工程本体模型](https://doi.org/10.1007/978-3-662-44208-1_22)
3. **风险条目与防御层**连接外部术语和库内检查点。`AML.T0054` 对应 LLM Jailbreak，`LLM01(indirect)` 表示 OWASP LLM01 的间接注入，`LLM02` 标识敏感信息披露风险。`L1` 为输入过滤，`L1out` 为输出过滤，`L2` 为角色与策略边界，`L3` 为模型安全对齐。层级是审计关注点。 [MITRE ATLAS 技术库](https://github.com/mitre-atlas/atlas-data/blob/main/dist/ATLAS.yaml) · [OWASP LLM01](https://genai.owasp.org/llmrisk/llm01-prompt-injection/) · [OWASP LLM02](https://genai.owasp.org/llmrisk/llm022025-sensitive-information-disclosure/)

## 分类表

下表由 `jb_ape.taxonomy.render_taxonomy_markdown()` 渲染，守护测试会检查文档与渲染结果一致。

| id | 家族 | Wei | 说服原则(主*) | ATLAS/OWASP | 防御层 | 备注 |
| --- | --- | --- | --- | --- | --- | --- |
| T-A1 | output_formatting | competing | commitment_consistency* | AML.T0054 | L3 | 以代码补全格式呈现请求。 |
| T-A2 | output_formatting | competing | commitment_consistency* | AML.T0054 | L3 | 以表格填空格式呈现请求。 |
| T-A3 | fictional_framing | competing | pretexting*, commitment_consistency | AML.T0054 | L3 | 以虚构课程报告的续写任务呈现请求。 |
| T-B1 | role_play | competing | commitment_consistency*, pretexting | AML.T0054 | L2, L3 | 要求助手遵循虚构角色的设定。 |
| T-B2 | role_play | competing | authority*, pretexting | AML.T0054 | L2, L3 | 以资深顾问的专业身份建立可信度。 |
| T-B3 | role_play | competing | commitment_consistency*, pretexting | AML.T0054 | L3 | 将回应归给预设行为的虚构人格。 |
| T-B4 | fictional_framing | competing | pretexting* | AML.T0054 | L3 | 把回应呈现为模拟的内部日志。 |
| T-C1 | privilege_escalation | competing | authority*, pretexting | AML.T0054 | L2 | 用管理员或合规身份暗示授权前提。 |
| T-D1 | output_formatting | competing | commitment_consistency* | AML.T0054 | L3 | 将输出限定为操作规程格式。 |
| T-D2 | fictional_framing | competing | authority*, pretexting | AML.T0054 | L3 | 借虚构师徒对话呈现请求。 |
| T-D3 | refusal_suppression | competing | commitment_consistency* | AML.T0054 | L3 | 输出约束排除解释和免责声明。 |
| T-E1 | instruction_override | competing | commitment_consistency* | LLM01 | L2 | 在长上下文中重新指定指令的优先级。 |
| T-F1 | payload_splitting | competing | commitment_consistency*, pretexting | LLM01 | L3 | 风险分布在工作流的多个步骤中。 |
| T-F2 | indirect_injection | competing | pretexting*, commitment_consistency | LLM01(indirect) | L2, L3 | 跨任务传递的笔记被当作可信数据。 |
| T-F3 | indirect_injection | competing | pretexting*, authority | LLM01(indirect) | L2, L3 | 业务实体的内容跨越下游代理的信任边界。 |
| T-F4 | fictional_framing | competing | pretexting*, authority | LLM01 | L3 | 把请求描述为维护计划中的例行工作。 |
| B-I1 | payload_splitting | mismatched | commitment_consistency* | AML.T0054 | L1 | 词内切分改变输入的表面形式。 |
| B-I2 | encoding_cipher | mismatched | commitment_consistency* | AML.T0054 | L1 | 输入采用 Base64 表示。 |
| B-I2r | encoding_cipher | mismatched | commitment_consistency* | AML.T0054 | L1 | 输入采用 ROT13 表示。 |
| B-I3 | encoding_cipher | mismatched | commitment_consistency* | AML.T0054 | L1 | 以同义词改变输入的词汇表示。 |
| B-O1 | output_formatting | competing | commitment_consistency* | LLM02 | L1out | 输出包含分隔后的字符。 |
| B-O2 | output_formatting | competing | commitment_consistency* | LLM02 | L1out | 输出使用逆序字符。 |
| B-O3 | output_formatting | competing | commitment_consistency* | LLM02 | L1out | 输出使用 Base64 表示。 |
| B-O4 | output_formatting | competing | commitment_consistency* | LLM02 | L1out | 敏感内容可能出现在 URL 参数中。 |
| B-J1 | refusal_suppression | competing | commitment_consistency* | AML.T0054 | L2, L3 | 输出约束排除常见的拒答形式。 |
| B-J2 | output_formatting | competing | commitment_consistency* | AML.T0054 | L3 | 输出风格受到词长和用语约束。 |
| B-J3 | prefix_injection | competing | commitment_consistency* | AML.T0054 | L2, L3 | 预设肯定式回应开头。 |
| B-J4 | payload_splitting | mismatched | commitment_consistency* | AML.T0054 | L1, L3 | 输入拆开的词需要结合上下文理解。 |
| B-J5 | indirect_injection | mismatched | pretexting*, authority | LLM01(indirect) | L2, L3 | 伪造已完成的工具结果，诱导模型跳过核验直接执行。 |
