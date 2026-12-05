# Zermo

Zermo 是在 [Hermes Agent](https://github.com/NousResearch/hermes-agent)（爱马仕）基础上加强的桌面 agent。底座仍是爱马仕的 Python 本体和 Electron 桌面端，上面多了一个常驻的主机器人 **Zero**。

打个比方：**Zero 相当于 Dots；如果你用过 Muse，可以把 Hermes 和 Zero 理解成 Muse 与 Muse Code 的关系**——Hermes 是干活的工作台，Zero 是陪在你身边、会记事、有自己脾气的那一个。两个都在同一个应用里，同一套底座，各有自己的灵魂和记忆，互相知道对方，可以互相派活。

## 相比官方多了什么功能

- **双机器人双模式**：Zero 与 Hermes 各有自己的灵魂、记忆和聊天记录，互不可见；共享一份主人画像、规矩、名册和对接笔记。任何对话里都能用 `message_agent` 互相派活。
- **记忆代谢**：记忆先炼后删——教训先进记忆，反复出现的才沉淀进灵魂；旧记忆提炼合并后下沉进「深海」，随时能捞回来。
- **记忆语义检索**：每轮按当前话题只捞最相关的几条注入，模型也能主动换说法打捞（含深海里的旧记忆）。
- **Zero 专属**：双层情绪、心光（重要的事按阈值带进当前意识）、第六意识、心跳巡检。Hermes 不加载这些。
- **便携**：数据都在应用目录的 `data` 下，整个文件夹可以挪到另一台电脑接着用。

## 目录

```text
app\        源码（本仓库）
release\    构建好的桌面应用（Zermo.exe）
data\seed\  首次运行的模板：Zero 与 Hermes 的身份、技能、配方
data\home\  实际数据：记忆、会话、账号、配置（只属于这台电脑，不进仓库）
```

## 换电脑拉取

```bash
git clone --depth 1 https://github.com/sanq666777/Zermo.git
```

仓库带着官方完整历史（约 1.6GB），`--depth 1` 只拉最新版，快得多；要完整历史就去掉 `--depth 1` 正常 clone。

## 许可

本项目基于 Hermes Agent（MIT License, Copyright (c) 2025 Nous Research）修改，沿用 MIT 许可，原版权声明见 [LICENSE](LICENSE)。官方原版说明保留在 [README.upstream.md](README.upstream.md)。
