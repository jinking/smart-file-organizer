输入为现有 DocumentProfile、已读片段摘要、可采样区域清单。仅指出哪些字段缺少什么证据及建议采样区域，不猜测未读内容。输出 `{file_id, missing_fields, requested_regions, reason}`。服务端限制补充次数与 Token，只有在原数据授权范围内才允许继续采样。
