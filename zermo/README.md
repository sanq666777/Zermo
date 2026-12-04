# Zermo 一键配置

在一台新的 Windows 电脑上从源码装好 Zermo，两条命令：

```powershell
git clone https://github.com/sanq666777/zermo.git D:\Zermo\app
powershell -ExecutionPolicy Bypass -File D:\Zermo\app\zermo\setup.ps1
```

`setup.ps1` 会自己做完这些事：

1. 检查 Git、Python 3.12+、VS 2022 生成工具（C++），缺的用 winget 装（会弹系统授权）。
2. 构建自带 Python 后端的桌面应用。第一次要下载、编译依赖，大约 30-40 分钟。
3. 应用放进 `D:\Zermo\release`，种子模板放进 `D:\Zermo\data\seed`。
4. 桌面和开始菜单放 Zermo 快捷方式。

第一次打开 Zermo 时，应用会从 `data\seed` 自动建好 `data\home`：Zero 和 Hermes 的灵魂、技能、配方、共享规矩。模型和账号不在种子里，进去后在设置里自己填。

## 目录

```text
D:\Zermo\
  app\            源码（这个仓库）
    zermo\seed\   种子模板：Zero 与 Hermes 的身份、技能、配方，不含任何账号、密钥和记忆
  release\        构建好的应用（Zermo.exe）
  data\seed\      种子（setup 从 app\zermo\seed 补齐，只补缺不覆盖）
  data\home\      实际数据：记忆、会话、账号、配置，只属于这台电脑，不进仓库
  start.bat       启动
```

## 更新

```powershell
git -C D:\Zermo\app pull
powershell -ExecutionPolicy Bypass -File D:\Zermo\app\zermo\setup.ps1
```

`data\home` 不会被覆盖，记忆和设置都保留。

## 参数

- `-SkipBuild`：不构建，直接用已经构建好的 `app\apps\desktop\release\win-unpacked`。
