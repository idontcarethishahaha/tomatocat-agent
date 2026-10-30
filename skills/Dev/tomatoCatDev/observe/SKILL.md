---
name: Dev/tomatoCatDev/observe
description: TomatoCat 可观测性、observe.db、Dashboard API 与 Web 前端开发指南
metadata: {"skill": {"parent": "Dev/tomatoCatDev", "triggers": ["可观测", "观测", "observe", "仪表盘", "dashboard", "前端", "面板", "turn", "RAG日志"]}}
---

# Observe 模块 - 可观测性与 Dashboard 代码导航

## 模块定位

三层结构：`plugins/observe/` 在事件发生时把 turn/RAG/记忆写入/全局错误写入 `workspace/observe/observe.db`；`tomatocat/observe_reader.py` 以快照模式只读该库；`tomatocat/dashboard_api.py` 把读取结果暴露为 `/api/observe/*` 端点；`frontend/` 的 Vue 页面消费这些端点。排查 Agent 行为（token、缓存命中、工具链、RAG 命中）优先走 Dashboard，不要直接开 sqlite 文件。

## 目录与文件职责

```text
plugins/observe/
├─ plugin.py         # ObservePlugin：订阅 EventBus，组装 trace 入队
├─ writer.py         # TraceWriter：异步队列 + 批量写 observe.db，退出前 drain
├─ events.py         # TurnTrace / RagQueryLog / RagHitLog / MemoryWriteTrace 数据类
├─ collector.py      # GlobalErrorCollector：全局 logging 钩子，捕获未处理异常
├─ retention.py      # run_retention_if_needed：按天清理过期数据
├─ db.py             # observe.db 建表与连接
└─ langfuse_sink.py  # 可选 Langfuse 上报（需 LANGFUSE_* 环境变量）

tomatocat/observe_reader.py  # 快照只读访问器：summary/turns/turn_detail/rag/memory/errors
tomatocat/dashboard_api.py   # FastAPI（uvicorn 独立线程），全部 /api/* 端点
frontend/                    # Vue 3 + Element Plus + Vite SPA
workspace/observe/observe.db # 观测数据库（运行时生成）
```

| 文件 | 职责 | 关键约定 |
|---|---|---|
| `plugins/observe/plugin.py` | 订阅 `TurnCommitted`/`RetrievalCompleted`/`MemoryWritten` | 观测异常不得拖垮主流程；terminate 时 `writer.drain()` 带 5s 超时 |
| `tomatocat/observe_reader.py` | `snapshot()` 复制 db+wal+shm 到临时目录后查询 | Windows 下运行中直接连 observe.db 会 disk I/O error，必须走快照 |
| `tomatocat/dashboard_api.py` | 阻塞 sqlite 查询用 `run_in_executor` 包裹，返回 `{items, total}` | 端点若是 `async def` 不得直接跑阻塞 IO |
| `frontend/src/views/Observability.vue` | 统计卡片 + 4 个标签页 + 详情弹窗 | 列表 `ts` 为 UTC ISO 字符串，展示须过 `fmtTs` 转本地时间 |
| `frontend/src/api/index.js` | axios 封装，`observeApi` 等 | baseURL `/api`，响应拦截器直接返回 `response.data` |

## observe.db 表结构

```text
turns          # ts, session_key, user_msg, llm_output, tool_calls(JSON数组),
               # history_messages, prompt_tokens, react_iteration_count,
               # react_input_sum_tokens, react_input_peak_tokens,
               # react_final_input_tokens, react_cache_prompt_tokens,
               # react_cache_hit_tokens, error, turn_id
rag_queries    # ts, caller(passive/tool), query, orig_query, aux_queries,
               # hits_json, injected_count, route_decision, error, turn_id
memory_writes  # ts, session_key, action, memory_type, item_id, summary,
               # superseded_ids, error, turn_id
global_errors  # fingerprint, bucket, error_type, message, traceback_text,
               # level, first_ts, last_ts, count, session_keys, status
```

缓存命中率 = `react_cache_hit_tokens / react_cache_prompt_tokens`；没有 `duration_ms` 列，时长类需求要自己在 events 层补采集。

## Dashboard API 与页面路由

```text
GET /api/observe/summary              # 概览统计（turns/rag/memory/errors/24h/总token）
GET /api/observe/turns                # ?q=&session=&page=&page_size= → {items,total}
GET /api/observe/turns/{turn_id}      # 详情（tool_calls 已解析，args 转 JSON 字符串）
GET /api/observe/rag                  # hits_json 已解析为 hits 数组
GET /api/observe/memory
GET /api/observe/errors
# 既有端点：/api/health /api/status /api/memory
#   DELETE /api/memory/{item_id}
#   GET  /api/memory/versions  +  POST /api/memory/versions/{version_name}/restore
#   GET  /api/skills  /api/skills/{skill_name}
#   /api/scheduler  /api/checkpoints  /api/files/list  /api/files/read
```

页面（hash 路由，侧边栏在 `App.vue`）：

```text
http://127.0.0.1:<server.port>/#/dashboard    # 总览
/#/memory        # 记忆管理（增删、版本恢复）
/#/skills        # 技能管理
/#/scheduler     # 定时任务
/#/checkpoints   # 检查点
/#/observe       # 可观测性（对话轮次/RAG 检索/记忆写入/全局错误）
/#/files         # 文件浏览器（仅限 workspace 内路径，防目录穿越）
```

端口来自 `config.toml` 的 `[server] port`（当前 2239），`main.py` 启动时传入 `DashboardAPI`。

## 前端构建与验证

```powershell
cd frontend
npm.cmd run build        # 产物输出到 frontend/dist，FastAPI 静态挂载 /assets
```

- 改 `frontend/src/**` 后必须重新 build，后端只服务 `dist/` 静态文件。
- 执行策略限制下用 `npm.cmd` 而非 `npm`。
- 验证顺序：`/api/observe/summary` 返回非 0 统计 → 页面 4 个标签页出数据 → turns 详情弹窗 → 全局错误堆栈弹窗。

## 常见问题与定位

| 现象 | 定位顺序 |
|---|---|
| 页面 404 / 统计全 0 | 端口是否被旧进程占用（重启应用）→ dist 是否重新 build |
| API 返回 `[[...]]` 而非 `{items,total}` | `run_in_executor` 的 tuple 必须在 `_run` 内组装成 dict |
| disk I/O error | 直连了运行中的 observe.db，改走 `observe_reader.snapshot()` |
| turn 无 tool_calls | 该轮可能是纯对话；`tool_calls` 解析失败看 writer 写入侧 |
| 时间显示偏差 | 库内 UTC ISO 字符串，前端必须 `new Date(ts)` 转本地展示 |
| 观测数据丢失 | TraceWriter 队列未 drain（检查 terminate 顺序与超时） |

## 修改守则

1. 新增观测维度：EventBus 事件 → `plugins/observe/events.py` 数据类 → writer 落表 → `observe_reader.py` 查询函数 → `dashboard_api.py` 端点 → 前端视图，全链路同步加。
2. observe 表加列时兼容旧行（缺列按 NULL/空处理），retention 不受影响。
3. 快照读取会在临时目录复制整个 db，大库时注意 `page_size` 上限（200）与查询耗时。
4. 不在 Dashboard API 暴露 key、token、完整消息正文以外的敏感环境信息。
