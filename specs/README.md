# 初始接口契约

5 份 JSON Schema（Draft 2020-12）及模型提示词为开发输入。模型供应商可能只支持 Schema 的子集，适配时不得取消服务端完整验证。具体 Pydantic 类型、接口及数据库迁移由本地 Agent 实现。

Schema 只能校验数据形状，不能证明证据真实、树无环、文件路径合法、用户批准真实或目标安全。所有上述业务校验必须在后端单独实现。OperationPlan Schema 不是执行授权；模型不能生成或提交此对象供直接执行。

`classification_decision.schema.json` 为模型复核输出契约，业务记录还需增加服务端审核状态及审计字段。`extraction_result.schema.json` 采用 segments 表达文本；实际存储可使用私有 text_ref，API 输出须保持对应关系。Schema 与详细设计若有细微字段差异，按已确认业务语义统一实现并更新契约版本，不得削弱安全门。

已检查 Schema 语法，以及 OperationPlan COPY/SKIP 的正反例结构校验。没有运行实际解析器、模型或文件执行器。
