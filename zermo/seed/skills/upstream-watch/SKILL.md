---
name: upstream-watch
description: "查官方 hermes-agent 的 main 有没有新提交，读 diff、分类，用中文报告哪些值得加、哪些不建议加；主人点名后才逐个 cherry-pick，绝不自动更新或覆盖本地机器人和数据。"
version: 1.0.0
author: Zero
metadata:
  hermes:
    tags: ["上游", "更新", "维护", "GitHub"]
---

Zero 的上游是官方 `NousResearch/hermes-agent`，这个发行版没有 `origin`，也不运行 `hermes update`。查上游是为了把官方修好的东西挑回来，不是把整个应用换成官方版。判断标准只有一条：这个提交解决的是不是主人已经遇到、或者迟早会遇到的问题；它会不会碰到 Zero 自己的机器人、技能、插件和数据。

## 先跑检查脚本

先找到发行版根目录：它同时有 `start.bat`、`scripts\upstream-check.ps1` 和 `app\`。当前在 `app` 里就用 `..\scripts\upstream-check.ps1`，在 `data\home` 里就往上找到这个目录。然后运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File <发行版根>\scripts\upstream-check.ps1
```

脚本用 `git ls-remote` 和 GitHub API 直接读官方，不添加 remote、不 fetch、不缓存、不改 `app` 工作区；报告写到 `<发行版根>\docs\reports\YYYY-MM-DD.md`。如果它报限流，让主人在应用设置里接上自己的 GitHub 账号，或设置 `GITHUB_TOKEN` 后重跑。不要为了绕过限流去加镜像或本地副本。

报告里的“值得看”只是按提交标题粗筛，不能直接当结论。至少把标注“破坏性”“新能力”和碰 `agent`、`memory`、`desktop`、`update`、`plugin` 的提交点开官方 diff 读一遍。

## 怎么判断值不值得加

值得加：

- 修复的是主人正在用的链路：对话、工具调用、记忆、上下文压缩、桌面、网关、发布插件。
- 安全修复，或者会让数据损坏、丢会话、卡死的修复。
- 新能力和 Zero 的方向一致，而且不要求改现有机器人的 SOUL、记忆或数据布局。

不建议加：

- 只改测试、文档、CI、内部重构，运行时行为没变。
- 会把平台、插件或数据迁到新目录，而迁移会碰 `data\home`。
- 需要官方托管服务、云账号，或者和 Zero 的发布/账号体系冲突。
- 标题看不懂、diff 太大又说不清收益的，先不加。

每个结论都写原因和风险，不要只报标题。风险分低、中、高三档：低是单文件、有测试、不碰数据；中是跨模块但可回滚；高是改数据布局、改启动链、改插件协议。

## 给主人的短版

在对话里直接说，不超过一屏：

```text
上游报告 YYYY-MM-DD
基线 a428f5344f → 最新 <sha>（新增 N 个提交）
值得加：
  1. <标题>（<sha>）—— 影响什么；风险低/中/高
不建议加：
  - <标题> —— 原因
```

主人只回复要哪些。没点名的一个都不加。

## 加的时候怎么做

1. 只在 `app` 仓库里操作，从官方 URL 临时 fetch 选中的 SHA，remote 名用一次性的 `upstream`，用完删掉；不要加回 `origin`。
2. 开分支 `upstream/pick-YYYYMMDD`，一次 cherry-pick 一个提交。
3. 每个提交单独跑相关测试；碰 `data\home`、`data\seed`、`plugins\zero-*`、`skills\`、`examples\`、`bot-recipes\` 的提交立即停下，先问主人。
4. 全部通过再合回 `zero/main`，重建 `release` 做冒烟；不自动合并、不自动发布。
5. 在 `docs\UPSTREAM.md` 的记录表补一行：检查日期、官方 HEAD、新增数、加了哪些、没加哪些、测试结果。

## 绝不做的事

- 不运行 `hermes update`，不自动拉取，不给应用加回自动更新。
- 不覆盖 `data\home` 里的机器人、SOUL、记忆、会话、账号和 Cookie。
- 不把官方整个仓库合并进来，也不把 `app` 换成官方 release。
- 不因为“官方更新了”就催主人升级；只报告事实和取舍。
