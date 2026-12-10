# ADR 模板

创建条件、位置和文档交接统一见 [domain-modeling](domain-modeling.md)；本文件只维护内容格式。

## 最小结构

```md
# 〈决策标题〉

〈用一至三句说明背景、决定及理由。〉
```

单段即可表达清楚时无需增加章节，确认来源可引用现有任务记录。
候选或已被替代的决定须明确标注状态；已确认短记录不必再填写一组重复字段。

## 按需补充

- **Status**：`proposed` / `accepted` / `deprecated` / `superseded` 及变化依据；被取代时附替代文档链接。
- **Considered Options**：值得保留的备选方案和排除理由。
- **Consequences**：非显然的后续影响与接受的代价。
- **Evidence**：关联任务、设计决策和确认记录。
