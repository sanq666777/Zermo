# 种子数据

这里放的是**可以公开**的初始内容。首次启动时由 `scripts\init-home.ps1` 复制到 `data\home`，之后只补缺，不覆盖已有文件。

## 结构

```text
seed\
  profiles\
    default\        Zero 默认机器人：SOUL、WRITING、配置、技能、空记忆、first-meet
    director\       导演示例机器人：SOUL、技能、验收题、first-meet
  plugins\          zero-distribute、qqbot、weixin
  skills\           所有机器人共享的自定义技能
  examples\         例子库种子：300 张外部卡、20 张真实错题、10 张定稿好例
  bot-recipes\      能力配方，用来重建机器人
  bot-packs\        能力包：整套技能一次装到任何机器人上（如 director）
  shared\           所有机器人共用的共享记忆：画像正本、画像参考、共享规矩
```

## 复制规则

- `profiles\default\*` → `data\home\*`（默认机器人就是 home 根目录）
- `profiles\<名字>\*` → `data\home\profiles\<名字>\*`
- `plugins\*` → `data\home\plugins\*`
- `skills\*` → `data\home\skills\*`
- `examples\*` → `data\home\examples\*`
- `bot-recipes\*` → `data\home\bot-recipes\*`
- `bot-packs\*` → `data\home\bot-packs\*`
- `shared\*` → `data\home\shared\*`

已有文件一律不覆盖。重置机器人用应用里的「重置记忆 / 重置档案」：先备份，再回到 `first-meet` 的初见身份，技能、例子、错题和项目记忆不动。只有误删恢复才删目录后运行 `install.ps1` 或 `scripts\init-home.ps1`。

## 不要放进来

账号、Cookie、Token、API Key、会话记录、真实记忆、日志、备份。这些只属于 `data\home`。
