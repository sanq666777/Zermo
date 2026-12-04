# Zermo · 接手须知（每个新会话 / agent 开工前必读）

## 开工流程（死规矩）

1. 先读本文件，再读私有仓 `sanq666777/zermo-private` 的 `HANDOVER.md` **最新一条**。
2. 先向主人用中文复述现状（做到哪、还剩什么、有什么风险），**等主人确认再动手**。
3. 每一次改完东西，收尾必须做三件事，缺一件就算没改完：
   1. 把本轮交接写进私有仓 `HANDOVER.md`（新的一条放最上面，没有文件就按里面的模板建）；
   2. 公开仓 `sanq666777/zermo` commit + push；
   3. 私有仓 `sanq666777/zermo-private` commit + push。
4. 修改记录、改动过程只写进私有仓；公开仓只放代码和面向用户的说明。

## 这是什么

Zermo 是在官方 Hermes Agent（爱马仕，MIT）基础上继续加强的桌面 agent，只有**一个应用**。里面两个内置机器人地位平等，都是默认的、都不能删：

- **Hermes**（profile `default`）：干活的工作台。
- **Zero**（profile `zero`）：个人智能体，像 Muse 一样陪在主人身边，会记事、有自己的脾气。

两者同一套底座、各自独立的灵魂（`SOUL.md`）和记忆，共享主人画像、规矩、名册和对接笔记；是伙伴关系，可以用 `message_agent` 互相派活。

## 目录（便携布局）

```text
<根>\app\            本仓库（源码，分支 zero/main → 推到 origin main）
<根>\release\        构建好的应用（Zermo.exe）
<根>\data\seed\      首次运行的种子（仓库里的 zermo/seed 是它的正本）
<根>\data\home\      实际数据：记忆、会话、账号、配置（只属于本机，绝不进仓库）
```

一键配置见 `zermo/README.md`（`zermo/setup.ps1`）。

## 铁律

1. **优化，不是重做。** 沿用爱马仕现有框架和目录，每处只改出问题的那几行。
2. **记忆、遗忘（深海）、例子库是本体代码，不是插件。** 重置档案后用的仍是我们改过的逻辑。
3. **识海、心光、第六意识、双层情绪只给 Zero**（`agent/zero_only.py::is_zero()`），Hermes 不加载。
4. **加了就要能触发。** 每样新能力要有触发入口、调用方和真实运行日志（固定前缀，如 `[recall]`、`[recent-chats]`、`[mood]`、`[heart-light]`）。
5. **提示词不写模型名、不写身份台词。** 身份只来自 `SOUL.md`；注入文本讲做法和理由，不给照念的句子。
6. **回答长短跟着问题走**，提示词里的环境、名册、技能是查的资料，不是自我介绍。
7. **测试只在隔离的 home 里跑，测完删干净**；`data\home` 与种子不留测试残留。
8. **发布测试一律 dryRun**，真发必须主人明确说。
9. **公开仓不能出现**：平台账号、Cookie、登录态、密钥、令牌、本机端点、个人路径。推送前扫一遍 diff。

## 构建与验证

- 构建：`D:\Hermes-Zero\.build\build-c879.bat`（加载 VS 生成工具后调 `scripts/bundles/desktop.py --variant bundled`）。
  **构建期间不要往 `app` 里写任何文件**（包括日志），否则会因“源码不干净”失败；日志写到 `app` 外面。
- 改了 Python 想立刻在本机生效：复制到 `release\resources\agent-payload\hermes-agent\` 对应位置，**并删掉对应的 `__pycache__\*.pyc`**（payload 的 pyc 不校验源码）。
- 换新版：先关应用，复制 `apps\desktop\release\win-unpacked` → `release`，再写 `.zero-fork` 标记。

## 同步官方上游

官方是 `NousResearch/hermes-agent`。只读 fetch 到 `refs/upstream-check/main`，在单独分支合并，官方新结构和修复全部收下、我们的行为保留，测完再并回 `zero/main`。不运行 `hermes update`，不自动更新。
