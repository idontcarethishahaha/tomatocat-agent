---
name: Dev/tomatoCatDev/memory
description: TomatoCat 记忆系统、抽象 MemoryEngine、文件/向量双层存储、双路召回与整合开发指南
metadata: {"skill": {"parent": "Dev/tomatoCatDev", "triggers": ["memory", "记忆", "MemoryEngine", "SQLite", "Numpy", "向量", "召回", "检索", "RRF", "PENDING", "整合", "consolidate", "memory_type"]}}
---

# Memory 模块 - 记忆系统代码导航

## 模块定位

Memory 决定 Agent 能否长期理解用户。当前实现不是单一引擎，而是三层叠加：

1. **抽象层**：`tomatocat/core/memory/engine.py` 定义统一的 `MemoryEngine` 接口与协议（ingest / query / mutate / admin）。
2. **默认引擎**：`tomatocat/plugins/default_memory/engine.py` 的 `DefaultMemoryEngine` 装配文件记忆与向量记忆，是 `main.py` 实际使用的引擎。
3. **底层实现**：兼容文件记忆 `tomatocat/memory.py`（`FileMemoryEngine`）与结构化向量记忆 `tomatocat/memory2/`（`store` / `embedder` / `retriever`）。

> 注意：代码中**没有“五层记忆”这个概念**。真实模型是「文件记忆 + 向量记忆」双层，记忆内容按 4 个类型分类：`preference` / `event` / `procedure` / `profile`。`memory.py` 明确标注“情感轨迹层尚未实现”。

## 目录与文件职责

```text
tomatocat/
├─ core/memory/engine.py        # 抽象 MemoryEngine + 数据类 + ingest/query/mutate/admin 协议
├─ plugins/default_memory/
│  ├─ plugin.py                 # DefaultMemoryPlugin.build() → MemoryPluginRuntime（装配入口）
│  └─ engine.py                 # DefaultMemoryEngine：装配文件记忆 + 向量记忆，main.py 使用
├─ memory.py                    # FileMemoryEngine：SELF/MEMORY/PENDING/HISTORY/journal/vectors.json
└─ memory2/
   ├─ store.py                  # VectorMemoryStore：SQLite 元数据 + Numpy 向量
   ├─ embedder.py               # Embedder：embedding 请求与降级
   └─ retriever.py              # Retriever：双路召回 + RRF + 注入块

plugins/
├─ memory2/plugin.py            # memory_search/add/list/delete（复用主引擎 store/embedder）
└─ memory/plugin.py             # 兼容工具插件（memorize 等，走 core.memory 的 mutation）
```

| 文件 | 职责 | 关键函数/类 |
|---|---|---|
| `core/memory/engine.py` | 定义 `MemoryScope`/`MemoryQuery`/`MemoryMutation` 等数据类与四个 Protocol、抽象基类 | `MemoryEngine`、`MemoryIngestApi`、`MemoryRetrievalApi`、`MemoryWriteApi`、`MemoryAdminApi` |
| `plugins/default_memory/plugin.py` | 引擎装配工厂，返回可关闭的运行时 | `DefaultMemoryPlugin.build`、`MemoryPluginRuntime` |
| `plugins/default_memory/engine.py` | 组合文件记忆 + 向量记忆，对外暴露统一接口 | `DefaultMemoryEngine`、`ingest`、`query`、`mutate`、`extract_and_pending`、`consolidate` |
| `memory.py` | 文件后端：自我认知、长期画像、PENDING、事件日志、日记、旧向量索引 | `FileMemoryEngine`、`extract_and_pending`、`consolidate`、`get_context_block` |
| `memory2/store.py` | SQLite 初始化、hash 去重、向量增删查、关键词分、时间衰减 | `VectorMemoryStore`、`MemoryItem`、`MemoryHit` |
| `memory2/embedder.py` | embedding 模型调用、维度与不可用降级 | `Embedder` |
| `memory2/retriever.py` | semantic/keyword 搜索、RRF、上下文格式化 | `Retriever`、`MemoryHit` |
| `plugins/memory2/plugin.py` | 面向 LLM 的工具接口 | `memory_search/add/list/delete` |

## 装配与数据流

`main.py` 中 `DefaultMemoryPlugin.build(MemoryPluginBuildDeps(...))` 返回 `MemoryPluginRuntime`，其 `engine` 即 `DefaultMemoryEngine`；`closeables` 在关闭时释放。

```text
对话完成
  → agent._post_conversation_memory()
  → engine.extract_and_pending(user, assistant, llm)   # 文件记忆 LLM 抽取碎片
      ├→ FileMemoryEngine 写 PENDING.md
      └→ 逐条 engine.ingest(...)  # 结构化写入向量库
  → engine.tick_conversation() / engine.consolidate()  # 计数触发整合
  → FileMemoryEngine 更新 SELF.md / MEMORY.md，清空 PENDING
```

`DefaultMemoryEngine._infer_memory_type()` 会把抽取结果归到 `preference` / `procedure` / `event` / `profile`。

## 检索链路

```text
agent._handle_message_impl()
  → engine.query(MemoryQuery(text, intent, scope, limit))
  → Retriever.query()
       → _semantic_search()   ┐
       → _keyword_search()    ├→ _merge_with_rrf()
  → build_inject_block()
  → 注入系统提示 / 上下文
  → EventBus.enqueue(RetrievalCompleted)
```

语义和关键词是互补路径，任一路失败时另一条仍可返回结果。RRF 要处理空候选、重复 item、并列分数和 top-k 边界；不能随意替换既有排序契约。

## 持久化与隔离约定

- 向量库路径为 `workspace/memory2/memory.db`，`vec_dim` 默认 1024；`content_hash` 用于规范化内容去重。
- `FileMemoryEngine` 落在 workspace 的 Markdown 文件（SELF/MEMORY/PENDING/HISTORY）与 `journal/`、`vectors.json`。
- 向量维度、归一化方式、SQLite 文件路径必须与历史数据兼容。
- PENDING 只有在持久化成功后才能清理；整合失败要保留原文和错误信息。
- `reinforce`/`_time_decay` 有上下限，重复对话不能无限放大重要性。
- 用户/会话隔离通过 `MemoryScope(session_key, channel, chat_id)` 在写入、召回、删除全链路生效。
- 记忆写入成功后才发出 `MemoryWritten`。

## 常见问题与定位

| 现象 | 定位顺序 |
|---|---|
| 刚写入搜不到 | 写入完成 → embedding → DB 路径 → 类型/session 过滤 → top-k |
| 相关性差 | query 规范化 → 关键词提取 → cosine → 两路候选 → RRF |
| 记忆重复 | content hash → 并发写入 → PENDING 去重 → 整合触发 |
| 上下文过长 | 注入配额 → top-k → 单条截断 → Agent token 压力 |
| 重启丢失 | SQLite 文件 → schema 初始化 → vector 列 → workspace 配置 |
| 工具报“记忆系统未就绪” | `manager.context["memory_engine"]` 是否注入 → 插件复用兜底分支 |

## 变更边界

改 `store.py` 先考虑已有数据库迁移；改评分必须保留单路/双路/空库样例；改整合必须验证 PENDING、计数重置和 `MemoryWritten`；改注入格式必须检查 Agent 系统提示和 token 截断。不要为了“看起来更智能”引入新的向量数据库或依赖，除非先完成方案评估。

## 验证清单

```text
[ ] add → search → list → delete（memory_search/add/list/delete）
[ ] 语义命中、关键词命中、双路命中、空结果
[ ] embedding 不可用时降级
[ ] 重复写入与 reinforce 计数边界
[ ] PENDING 整合成功/失败恢复
[ ] 重启后 SQLite 与 Markdown 可读取
[ ] RetrievalCompleted/MemoryWritten 字段完整
```
