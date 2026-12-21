# KCL 联机插件（plugins/multiplayer）

**作者：亦闲君　状态：陶瓦直连 + 官方核心自动接入 0.3.0　依赖：无自建服务器**

> **版权信息：Terracotta | 陶瓦联机 © Burning_TNT**（基于 EasyTier 的去中心化 P2P 异地组网）
> 官方仓库 <https://github.com/burningtnt/Terracotta>，许可 `AGPL-3.0-or-later`。
> 本插件**不打包、不链接、不修改**官方二进制，只通过官方本地 HTTP API 与未修改的
> 官方程序交互，因此按上游附加例外不使本插件被 AGPL 覆盖。0.3.0 起核心在首次使用时
> 从官方 Releases 下载（不随插件分发）。接入界面时请在明显处保留上述版权标注。

严格遵守 [KCL 开发守则 issue #2](https://github.com/hujiao233/KCL-Minecraft-Launcher-Project/issues/2)。

---

## 一、边界声明（最重要）

本插件主体是**纯新增目录**。经创始人（亦闲君）2026-12-20 明确授权「加到我现在的 KCL 中，做一个 UI 试一下（增加一个选项卡）」，
对本体做了**两处最小、可整段移除的接入**，其余本体现有文件一个字没改（详见第六节）：

| 文件 | 负责人（issue #2） | 本插件动作 |
| --- | --- | --- |
| `main.py` | WikiStf、hujiao2333 | 不改 |
| `ui/index.html` | WikiStf、hujiao2333 | 只**新增**「联机」选项卡、一个 `page-mp` section 与独立 JS 段；现有功能逻辑不动 |
| `server.py` | hujiao2333 | 只在文件**末尾**加 5 行可选 Blueprint 挂载（try/except），现有路由/函数不动 |
| `core.py` | 全员共用 | 不改 |
| `version.py` / `game.py` | 亦闲君 | 不改，只读调用 `build_command`、`precheck`、`check_ready` |
| `auth.py` / `mods.py` / `world.py` | 认证/模组/存档方向 | 不改，只读调用 `world.list_worlds()` |
| `bootstrap_exe.py` / `prepare_runtime.py` / `build_exe.py` | hujiao2333 | 不改，不碰打包 |
| `tests/`（本体测试） | 测试：Liver | 不改；插件测试放在 `plugins/multiplayer/tests/` |
| `upd_*.py` / `update_server.py` | zhangZHANG20252025 | 不改 |

对接方式只有「只读调用」，不 monkey-patch、不改配置结构、不改用户数据格式。
若其他成员同时开发，本目录可以整目录复制/删除，对本体零影响。

### 可加入 issue #2 分工表的新条目（只新增，不动别人条目）

```
联机插件 / 多人联机结构 | plugins/multiplayer/ | 亦闲君
```

### 本体接入（试验，2026-12-20）

用户要求「加到现在用的 KCL 里、增加一个选项卡试一下」，因此新增 `bridge.py`
（插件自有 Flask Blueprint，`/api/mp/*`），并在本体做了**仅三处、可整段撤销**的接入：

| 本体文件 | 改动 |
| --- | --- |
| `server.py` | 文件末尾加 5 行 `try: from plugins.multiplayer import bridge; app.register_blueprint(...)`，插件缺失/报错时打印一行提示并跳过，不影响任何现有路由 |
| `ui/index.html` | 新增 `data-page="mp"` 导航按钮与 `#page-mp` section（自带 `<style>`，类名 `mp-` 前缀）；`PAGE_TITLES` 加一项、`goto()` 加一行、`DOMContentLoaded` 加一行 `mpInit()`；新增独立 JS 段 `mpInit/mpRefresh/mpJobRender/mpResultRender`；`.nav` 加 `overflow-y:auto` 以免 11 个导航项溢出 |
| `ui/index.html` CSS | 只加上面那条 `.nav` 滚动属性，未改任何已有样式值 |

接口清单（全部由 `bridge.py` 提供）：

```
GET  /api/mp/status /worlds /core/check /job /log
POST /api/mp/decode /core/install /core/import /cancel /host /guest
```

耗时动作（装核心 / 开房 / 加入）都丢到后台线程，前端每秒轮询 `/api/mp/job`；
状态机中间态、下载进度、中文错误都会回传。界面顶部保留版权条
`Terracotta | 陶瓦联机 © Burning_TNT`。

**回退方式**：删掉 `server.py` 末尾挂载块与 `ui/index.html` 里的联机段，
或整个删掉 `plugins/`，本体即恢复原状。此接入**尚未 commit / push**，
只是本机试验；正式合并前应由界面负责人确认 `ui/index.html` 的改动。

---

## 二、能做什么

1. **直接连陶瓦 + 官方核心自动接入**：不自建服务器、不写第三方 provider 抽象当主流程，
   直接调用 [Terracotta | 陶瓦联机](https://github.com/burningtnt/Terracotta)
   官方组件的本地 HTTP API（`/state/scanning`、`/state/guesting`、`/state`、`/meta`）。
   首次使用由 `core_manager.py` 自动从官方 Releases 下载未修改的发行包
   （约 8 MB，多镜像切换、SHA-256 校验、可离线导入），解压到插件自有目录，
   **不再要求用户手动配路径**；`KCL_TERRACOTTA_PATH` 仍可显式覆盖。
2. **自动启动游戏 + 自动打开存档**：房主选好存档后，插件用
   `--quickPlaySingleplayer <存档文件夹>` 拉起游戏并直接进存档。
3. **自动连入**：客人加入后拿到陶瓦给的本地映射地址，用
   `--quickPlayMultiplayer <地址>` 自动启动游戏并连进房间。
4. **两种码互通**：
   - `U/NNNN-NNNN-SSSS-SSSS` 陶瓦官方房间码，发给用 HMCL / PCL CE / FCL 的朋友照样能进；
   - `KCLMP1-...` KCL 增强码，在官方房间码之外再带游戏版本与存档名，
     KCL 之间用它即可全自动（自动选版本 + 自动显示存档名 + 自动连入）。
5. **存档选择**：只读调用 `world.list_worlds()`，按文件夹名 / 完整路径 / 存档名选择，
   支持「局域网开发中」标记（`@dev` 一键选）。

`providers/`（Local / ZeroTier / Tailscale / 蒲公英）作为**扩展结构保留**，
但 0.2.0 起不再是主流程依赖；`cli providers` 仍可查看。

---

## 三、官方核心：自动接入（0.3.0 起）

**开箱即用**：第一次开房/加入时，`terracotta.ensure_running()` 会先复用已有实例，
没有就调用 `core_manager.ensure_core()` 自动获取官方核心：

| 步骤 | 做法 |
| --- | --- |
| 查版本 | `GET /repos/burningtnt/Terracotta/releases/latest`（GitHub 直连 → gh-proxy → ghfast） |
| 选包 | 按平台拼 `terracotta-<版本>-<平台>-pkg.tar.gz`，Windows x64 约 8 MB |
| 下载 | 三条线路依次尝试，可上报进度、可取消 |
| 校验 | 优先用 GitHub API 的 `sha256:` digest，另有内置已知指纹兜底；不通过直接报错 |
| 解压 | 标准库 `tarfile` 解官方 `.tar.gz`，只取普通文件、只落文件名，写 `manifest.json` |
| 启动 | Windows 先 `--hmcl2`、失败回退 `--hmcl`，其它平台 `--hmcl`；端口写入 `port.json` |

落盘目录：`%APPDATA%\CuibingLauncher\terracotta\`（可用 `KCL_MP_CORE_DIR` 覆盖）。
子进程的 `TMP`/`TEMP`/`TMPDIR` 指向插件自己的 `tmp/`，绕开陶瓦的全局互斥锁，
不与 HMCL 开的陶瓦抢主实例，日志也落在插件目录里。

手动管理（可选）：

```bash
py -3 -m plugins.multiplayer.cli core                  # 看安装状态
py -3 -m plugins.multiplayer.cli core --check          # 检查官方最新版本（只读）
py -3 -m plugins.multiplayer.cli core --install        # 提前装好，避免首次等待
py -3 -m plugins.multiplayer.cli core --install --force --tag v0.4.2
py -3 -m plugins.multiplayer.cli core --import D:\terracotta-0.4.2-windows-x86_64-pkg.tar.gz  # 离线导入
py -3 -m plugins.multiplayer.cli probe --close         # 检查能否拉起
```

若想用自备核心，把绝对路径设到 `KCL_TERRACOTTA_PATH`（或命令里用
`--terracotta-path`），显式配置优先级最高：

```bat
set KCL_TERRACOTTA_PATH=D:\Terracotta\terracotta.exe
```

若已在 HMCL / PCL CE 里打开过陶瓦，插件会读
`%TEMP%\terracotta\terracotta.lock`（以及插件自己 tmp 下的锁）直接复用那个实例，
**不会重复拉起进程**，也**不会主动关闭**别人启动的组件。

---

## 四、怎么用

在 KCL 根目录运行（无需装额外依赖）：

```bash
py -3 -m plugins.multiplayer.cli status                    # 核心与组件状态（只读）
py -3 -m plugins.multiplayer.cli core --install            # 提前装好官方核心
py -3 -m plugins.multiplayer.cli worlds                   # 列出存档
py -3 -m plugins.multiplayer.cli host @dev                 # 自动启动游戏 + 进存档 + 陶瓦开房
py -3 -m plugins.multiplayer.cli host 我的世界 --vid 1.20.1
py -3 -m plugins.multiplayer.cli guest U/YNZE-U61D-2206-HXRG      # 官方房间码
py -3 -m plugins.multiplayer.cli guest KCLMP1-xxxx        # KCL 增强码
py -3 -m plugins.multiplayer.cli decode U/YNZE-U61D-2206-HXRG
py -3 -m plugins.multiplayer.cli encode --room U/YNZE-U61D-2206-HXRG ^
        --world 家园 --folder Home_2026 --mc 1.20.1
```

Python API（给界面负责人接按钮用）：

```python
from plugins.multiplayer.orchestrator import start_host, start_guest, status

r = start_host(world_ref="@dev", account_name="", on_state=lambda s: print(s))
# r["ok"] 时：
#   r["room_code"]   官方房间码，发给 HMCL / PCL CE / FCL 用户
#   r["code"]        KCL 增强码，发给 KCL 用户
#   r["pretty_code"] 带空格便于念出来的版本

g = start_guest(code="U/YNZE-U61D-2206-HXRG", on_state=lambda s: print(s))
# g["ok"] 为真表示游戏已自动启动并连入陶瓦房间
```

`on_state(state_dict)` 会把陶瓦状态机的中间状态实时回调给界面：
`host-scanning` → `host-starting` → `host-ok`，
`guest-connecting` → `guest-starting` → `guest-ok`，以及 `exception`（带中文原因）。

界面若想自己控制"首次安装核心"的进度条，可直接调：

```python
from plugins.multiplayer import core_manager as cm

exe = cm.ensure_core(on_progress=lambda p: print(p["phase"], p["percent"]),
                     cancel=lambda: False)   # cancel 换成界面「取消」标志
# 也可 cm.check_update() / cm.install_from_file(path) / cm.status()
# 不传 auto_install=False 时，tc.ensure_running() 会自动做这件事
```

---

## 五、流程时序

**房主**

```
选存档 → 解析游戏版本
  → --quickPlaySingleplayer 启动游戏并直接进存档
  → 玩家在游戏里按 Esc → 对局域网开放（唯一需要手动的一次）
  → 陶瓦 /state/scanning 进入 host-scanning 扫描本机 MC 端口
  → host-starting（拉起 EasyTier 组网）
  → host-ok 拿到官方房间码 U/...
  → 生成 KCL 增强码（带版本 + 存档名）
```

**客人**

```
粘贴 U/... 或 KCLMP1-... → unwrap_code 解析出房间码 + 版本
  → 陶瓦 /state/guesting 进入 guest-connecting / guest-starting
  → guest-ok 拿到客人本地映射 url
  → --quickPlayMultiplayer <url> 自动启动游戏并连入
```

---

## 六、诚实的限制（不吹牛）

- **「对局域网开放」这一步仍需手动点一次**。Minecraft Java 版没有官方命令行参数
  能自动点 "Open to LAN"。插件负责自动启动游戏、自动进存档、自动出码/连入，
  但不往用户存档或实例里塞 Mod，也不注入任何东西。陶瓦的 `host-scanning`
  就是设计来扫描这一步产生的本机端口的。
- **Quick Play 参数** `--quickPlaySingleplayer` / `--quickPlayMultiplayer` 需要 MC 1.20+。
  老版本会退化成「启动到主菜单 + 界面提示手动进存档 / 手动输地址」，不会报错崩溃。
- **游戏版本**：官方房间码 `U/...` 不带版本信息，客人要么用 `--vid` 指定，
  要么靠本体已安装版本列表第一条；KCL 增强码才带版本，所以 KCL 之间更省事。
- **首次要联网下载核心**：官方二进制不随插件分发，首次使用需能访问 GitHub
  （或 gh-proxy / ghfast 镜像）下载约 8 MB 发行包；三条线路全失败会明确报错并提示
  `core --import` 离线导入，不会静默失败。装好之后离线也能用。
- **启动参数按官方版本兼容**：官方 `http-api.md`(v0.4.2) 记录的是 `--hmcl`，
  Windows 上插件先试 `--hmcl2` 再回退 `--hmcl`；两种都失败会汇总中文原因写进日志，
  便于以后官方改参数时排障。
- **网络**：陶瓦基于 EasyTier 打洞，能否连通取决于双方网络环境；
  插件只按官方状态机等待并翻译异常原因，不承诺 100% 打洞成功。
- **联机码不是安全凭证**：里面不放任何密钥，CRC32 只防手滑复制漏字符；
  陶瓦房间码本身才是加入凭证。

---

## 七、许可与合规

- 陶瓦官方组件：`AGPL-3.0-or-later` + 附加例外（见
  `sites/docs/integrations.md`）。本插件只做 HTTP IPC 调用，不打包 / 链接 / 修改
  官方二进制，并在界面明显处标注版权信息，符合例外条件。
- 0.3.0 的自动接入**只在运行时下载官方未修改的发行包并解压**，不把二进制纳入
  本仓库、不静态链接、不打补丁。若上游例外解释有变化，请重新评估；界面版权标注
  `Terracotta | 陶瓦联机 © Burning_TNT` 必须保留。
- 本插件自身代码与 KCL 本体保持同一协作规范，不含任何官方组件代码或二进制。
- 不提交密钥与用户数据；日志中的 `--accessToken` 会脱敏后写入。

---

## 八、测试与提交前自检

```bash
py -3 -m py_compile plugins/multiplayer/*.py plugins/multiplayer/providers/*.py plugins/multiplayer/tests/*.py
py -3 -m pytest plugins/multiplayer/tests -q
py -3 -m pytest tests -q          # 本体测试仍需全绿
git status                        # 应只多出 plugins/ 目录
git diff --stat                   # 本体 tracked 文件应为零改动
```

关键步骤都写进 `启动器日志.txt`（前缀 `[KCL-MP]`），日志路径可用环境变量
`KCL_MP_LOG` 覆盖；核心目录可用 `KCL_MP_CORE_DIR` 覆盖。
本机回环请求显式绕开系统代理，避免 `HTTP_PROXY` 劫持 127.0.0.1。
