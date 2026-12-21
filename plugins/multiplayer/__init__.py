"""KCL 联机插件（plugins/multiplayer）。

设计目标：不依赖自建服务器，直接连接 Terracotta | 陶瓦联机官方组件，
用官方房间码 U/... 与 KCL 增强码 KCLMP1-... 完成异地联机；
KCL 用户之间还能「自动启动游戏 + 自动打开存档 + 自动连入」。
0.3.0 起官方核心由 core_manager 首次使用时自动下载 / 校验 / 解压，
也可用 KCL_TERRACOTTA_PATH 显式指定自备核心，无需再手动配置。

边界（严格遵守 KCL issue #2）：
  - 本插件是**新增目录**，不修改 main.py / server.py / core.py /
    version.py / game.py / auth.py / mods.py / world.py 等任何本体现有文件。
  - 与本体只通过「只读调用」对接：world.list_worlds()、core.load()、
    game.build_command() 等；不 monkey-patch、不改配置结构。
  - 接入界面需要界面负责人（main.py 负责人）加一个入口按钮，
    调用本包的 orchestrator.start_host / start_guest 即可，无需改本插件。

版权 / 许可：Terracotta | 陶瓦联机 © Burning_TNT（AGPL-3.0-or-later）。
本插件不打包、不链接、不修改官方二进制，仅通过官方本地 HTTP API 与
未修改的官方程序交互，并在界面明显处标注上述版权信息。

版本：0.3.0（陶瓦直连 + 官方核心自动接入）
"""
