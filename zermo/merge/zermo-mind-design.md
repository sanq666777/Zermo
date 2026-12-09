# zermo-mind 插件设计（官方 v1.0.0）

装在 `<HERMES_HOME>/plugins/zermo-mind/`，只用官方公开接口，不改官方文件。一个插件里分两部分：

## 1. 记忆提供者（`ctx.register_memory_provider`）

官方每个 profile 允许挂一个外部记忆提供者，内置的 MEMORY.md / USER.md 照常工作，提供者是在它基础上补充（已核实：`agent/memory_provider.py` 的 MemoryProvider 接口）。

| 官方接口 | 什么时候调 | zermo-mind 用来做什么 | 来自旧 Zermo 的模块 |
|---|---|---|---|
| `system_prompt_block()` | 新会话拼提示词时一次 | 最近的对话（含上一个对话停在哪）、还没做完的事 | recent_conversations.py、open_work（旧 MEMORY kind=open） |
| `prefetch(query)` | 每轮回答之前 | 记忆召回（索引里跟这句话相关、但不在提示词里的旧条目、日记、归档、例子卡）+ “现在”一行：情绪、心光、任务合同 | memory_index.py、example_library.py、mood.py、heart_light.py、task_contract.py |
| `sync_turn(user, assistant)` | 每轮结束 | 更新情绪和心光信号；骨气检测；判断要不要给“还没做完的事”拍快照；写日记 | mood.py、heart_light.py、courage.py、open_work.py、background_review 的日记部分 |
| `get_tool_schemas()` / `handle_tool_call()` | 模型调用 | 新工具 `open_work`（记 / 更新 / 关闭一件没做完的事），代替以前在官方 memory 工具里加的 kind=open；`growth_card`（存例子 / 错误卡）；`soul_candidate`（提一条性格成长候选） | open_work、growth_memory.py、example_library.py、soul_exam.py |
| `on_memory_write()` | 官方 memory 工具每次写入 | 同步更新索引，记忆一变召回就跟着变 | memory_index.py |
| `on_pre_compress()` | 长对话压缩之前 | 把任务合同和还没做完的事交给官方压缩摘要，压缩后不会丢 | task_contract.py、open_work |
| `on_session_end()` | 会话真正结束 | 最后再给没做完的事拍一次快照 | open_work |

## 2. 普通插件 hook

| 官方接口 | 做什么 | 来自 |
|---|---|---|
| `register_hook("pre_verify")` | 交付闸门：改了文件却没验证，就先提醒一次；还是没验证，就在结尾追加一行“未验证” | deliver_gate.py |
| `register_system_prompt_section` | 共享名册、共享规矩、对接笔记（每段 4000 字以内，放在 after_memory） | shared_memory.py |
| `register_idle_task` / `ctx.fork_session` | 空闲时睡眠整理（合并重复记忆、归档旧的）；每天一次性格成长考试；长对话的任务快照复盘 | memory_metabolism.py、soul_gate.py、soul_exam.py、open_work 复盘 |
| 官方定时任务 | 提醒 | reminders.py 不搬，改用官方 cron |

## 不搬 / 改成别的做法

- 官方 memory 工具里加的 kind（open、bond 排序）：改由插件自己的工具和插件自己的提示词块处理。
- background_review 提示词里加的那几段：官方复盘仍负责写 MEMORY / USER；成长卡、性格候选、没做完的事交给插件自己的复盘（fork_session），只用插件自己的工具，不会把同一件事记两次。
- “只给 Zero”的开关（zero_only.py）：只剩一个主 agent，情绪、心光直接给 Hermes（default）。漫剧机器人默认不开，要开再加。
- message_agent 的改动：只剩一个主 agent，不需要了。

## 数据放哪

插件自己的状态放在 `<HERMES_HOME>/zermo-mind/`（索引库、情绪、心光、没做完的事、例子卡、日记）。都在 HERMES_HOME 里，官方 Backup & Transfer 会一并带走，不用实现 `backup_paths`。

## 顺序

1. 搭骨架，注册提供者，`prefetch` / `system_prompt_block` 返回空。先在隔离目录确认插件能加载、不拖慢启动、不报错。
2. 最近的对话和还没做完的事：今天刚修的“换对话接不上任务”，最先用真实对话测。
3. 记忆索引召回和例子卡。
4. 情绪、心光、骨气、任务合同、交付闸门。
5. 睡眠整理和性格考试。
6. 名册和规矩。
每做完一步就在隔离目录里用真实对话测一次，再做下一步。
