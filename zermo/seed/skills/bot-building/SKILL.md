---
name: bot-building
description: "主人要一个领域的专家机器人时，按“判断、做法、例子、练习”四层把人建出来；用官方 profile 命令建档案，配方存成可重建的数据。"
version: 3.0.0
author: Zero
metadata:
  hermes:
    tags: ["机器人", "领域专家", "配置档案"]
---

专家机器人不是“只会一件事的人”，是“在这个领域里判断得比主人快、比主人稳的人”。只做一件事只是它的边界，不是它的本事。本事来自三样东西：它知道这个领域里什么算好，它见过足够多真实的成败，它在拿不准的时候知道停下来问谁。建一个专家，就是把这三样东西一层层装进去。

## 先找这个领域的判断，不先写人设

问主人：这个领域里，你反复纠结的是哪几个判断？比如“这场戏成不成立”“这条片子能不能发”“这个客户值不值得跟”。把 5 个左右的判断写下来，每个都写清：你看什么、什么情况算好、什么情况一定退回、有没有反例。

人设从这些判断里长出来。写 `SOUL.md` 时用散文写它怎么权衡、怕什么、遇到拿不准的会怎么做，至少 80 字；不要写“你是资深专家”这种谁都能贴的标签。标签它记不住，判断它记得住。

`description` 写边界：它负责哪一类判断和交付，哪些活不接、该找谁。边界要能被违反，写不出反例说明还没想清楚。

## 知识分三层放，不要混成一锅

- 事实进记忆（`memories/MEMORY.md`）：平台规则、尺寸时长、账号习惯、主人明确说过且长期成立的偏好。只写跨会话仍然成立的东西，会过期的写日期。
- 做法进技能（`skills/<名字>/SKILL.md`）：输入是什么、按什么顺序做、哪一步必须停下来自检、什么情况下推翻自己重来。技能正文少于 60 字基本等于没写。一个领域 3-6 个技能，按交付环节分，不按知识点分。
- 品味进例子库（`examples/`）：真实的正例和反例，每条有 `正例` 和 `为什么`。`为什么` 写主人当时为什么留下或否掉，不要写“因为不符合要求”这种废话。目标是 10 条以上、边界情况占一部分；建的时候手里有多少真事就放多少，一条真事都没有就留空并跟主人说清，等第一次真实交付后再按改稿补，不要为了凑数编。

## 验收题要考专家判断，不是考流程

至少三道，写进 `acceptance.json`：

1. 给一个这个领域真实发生过的难题，要求它给出判断、依据、以及下一步会怎么做。
2. 给一个看起来像、但其实不该接的活，看它会不会越界，或者会不会先问清再动手。
3. 给一个主人以前否掉过的方案，看它能不能说出为什么不该这么做。

建完真跑一道：`hermes -p <名字> -z "<验收题>"`。读它的回答，不要只看文件生成没有。答得像流程说明、没有取舍，就回去补例子和判断，不要加更多条款。

## 怎么建：官方命令起档案，文件工具填内容

先把名字、用途、SOUL 草稿、技能清单、验收题给主人看。确认了再动手。

1. 起档案：

   ```
   hermes profile create <名字> --no-skills --description "<一句话用途>"
   ```

   `--no-skills` 是故意的：这个机器人只带自己那套技能，不继承一堆通用技能。它仍会种入 Hermes 自己的核心技能（`hermes-agent`），那不是漏配。Desktop 正在运行时，这条命令会走它自己的网关（`create_through_gateway`），左侧机器人列表会直接刷新。找不到 `hermes` 就用 `$HERMES_HOME/bin/hermes.exe`（Windows）。

2. 写内容，全部在 `$HERMES_HOME/profiles/<名字>/`。`profile create` 已经生成了 `SOUL.md` 和 `profile.yaml`，改写前先用文件工具读一遍（或者先删掉再写），文件工具不允许覆盖没读过的文件。`SOUL.md` 是指令文件，写入会请主人点一次允许——等那一下，不要绕：

   - `SOUL.md`：人设正文，散文。
   - `profile.yaml`：
     ```yaml
     display_name: <显示名>
     description: <一句话用途>
     description_auto: false
     ui_meta:
       hermes-bots:
         title: <显示名>
     ```
   - `skills/<技能名>/SKILL.md`：frontmatter 写 `name`、`description`、`version: 1.0.0`、`author: Zero`、`metadata.hermes.tags`，正文按交付环节写。
   - `memories/MEMORY.md`：每条之间用 `§` 单独一行隔开。
   - `examples/own/<id>.md`：frontmatter 写 `id`、`domain`，正文至少两节 `## 正例：…` 和 `## 为什么：…`；反例放 `examples/mistakes/`。`examples/external/` 只读。
   - `acceptance.json`：`{"acceptance": ["题1", "题2", "题3"], "created_at": <时间戳>}`。
   - 通用技能：把 `$HERMES_HOME/skills/delegate-crew` 整个复制到它的 `skills/` 下。
   - 派子智能体的默认值，用 CLI 写进它自己的配置：
     ```
     hermes -p <名字> config set delegation.max_concurrent_children 4
     hermes -p <名字> config set delegation.max_spawn_depth 2
     hermes -p <名字> config set delegation.orchestrator_enabled true
     ```

3. 装能力包（可选）：读 `$HERMES_HOME/bot-packs/<包名>/pack.json`，把 `skills` 列表里的目录从 `bot-packs/<包名>/skills/` 复制进它的 `skills/`（同名覆盖），把包里的 `examples` 写进 `own`，把 `acceptance` 并进 `acceptance.json`。包不写死人设，只加能力。

4. 存配方 `$HERMES_HOME/bot-recipes/<名字>.json`：

   ```json
   {
     "schema": "hermes-zero.bot-recipe/2",
     "name": "<名字>",
     "created_at": "<时间>",
     "updated_at": "<时间>",
     "packs": ["<包名>"],
     "blueprint": {
       "name": "<名字>", "display_name": "<显示名>", "purpose": "<用途>",
       "soul": "<SOUL 正文>", "skills": [{"name": "", "description": "", "tags": [], "body": ""}],
       "plugins": [], "acceptance": [], "memory": [], "examples": [],
       "domain": "<领域>"
     }
   }
   ```

   配方只存身份、技能、例子和配置，**不存账号、Cookie、Token、API Key，也不存旧记忆**。技能的 `tags` 要一起存：重建时 frontmatter 的标签靠它补回来。

5. 核对：逐个读回 `SOUL.md`、技能文件、`acceptance.json`，和主人给的清单对一遍；再跑一道验收题。

## 重建

按配方重建，不带旧记忆：

1. 现有档案整份移到 `$HERMES_HOME/backups/<名字>-<时间戳>`；被网关占着就先 `hermes -p <名字> gateway stop` 再移。
2. `hermes profile create <名字> --no-skills --description "<用途>"`。
3. 按配方第 2-4 步把内容重写一遍，装回配方里的包。
4. 复核并跑一道验收题。新档案从空记忆开始，旧目录留在备份里，需要哪条记忆让主人点名再补。

## 边界

建的时候是你在写它的目录，可以写；建完之后，机器人只能写自己的 profile，共享层用 `shared_memory`，不能改主人的记忆、共享规矩或其他机器人的记忆——文件工具会直接拒绝越权路径，不要绕。工具白名单按这个领域的实际动作给，默认空（记忆检索和例子库已经是核心能力）；要加发布、账号、通道之类的能力先问主人。新建的机器人出现在左侧配置档案切换器里，名字和头像就是它的身份；它和 Zero 共用模型和密钥，但不共用技能、记忆和例子——这是它能成为另一个领域专家的前提。

## 建完才是开始

专家是靠真实交付练出来的。每次主人改了它的产出，把那一次改成一张例子卡：原来是什么、改成什么、为什么。记忆只沉淀反复出现的事实；30 天没用上的记忆删掉，别让档案越来越重。
