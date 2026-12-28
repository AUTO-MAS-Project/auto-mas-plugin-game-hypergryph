<!-- auto-mas:i18n
{"display_name_i18n": {"zh_CN": "鹰角启动器", "zh_TW": "鷹角啟動器", "en": "Hypergryph Launcher", "de_DE": "Hypergryph Launcher", "ja": "Hypergryph ランチャー", "sv_SE": "Hypergryph Launcher"}, "description_i18n": {"zh_CN": "按发行渠道识别明日方舟和终末地的安装目录，管理游戏启动、更新与关闭。", "zh_TW": "依發行管道辨識明日方舟和終末地的安裝目錄，管理遊戲啟動、更新與關閉。", "en": "Find Arknights and Endfield installations by distribution and manage game startup, updates and shutdown.", "de_DE": "Installationen von Arknights und Endfield je nach Anbieter finden und Start, Updates und Beenden verwalten.", "ja": "配信元ごとにアークナイツとエンドフィールドのインストール先を検出し、起動、更新、終了を管理します。", "sv_SE": "Hitta installationer av Arknights och Endfield per distributör och hantera start, uppdatering och avslut."}, "tags_i18n": {"zh_CN": ["游戏适配"], "zh_TW": ["遊戲適配"], "en": ["Game adapter"], "de_DE": ["Spieladapter"], "ja": ["ゲームアダプター"], "sv_SE": ["Speladapter"]}}
-->

# 鹰角启动器游戏适配

在 Windows 的「游戏管理」中搜索已安装的《明日方舟》和《明日方舟：终末地》。同一渠道的同一启动器只需导入一次。两款游戏会分别显示为「明日方舟」和「明日方舟：终末地」两台设备，可单独启动、关闭和更新。新安装另一款游戏后，在已有启动器下刷新设备即可。不同渠道或独立安装的启动器分别导入。MaaEnd 只列出终末地设备，账号无需再次选择渠道。

| 发行渠道 | 添加方式 | 启动方式 |
| --- | --- | --- |
| 国服官服、B 服、国际服 | 搜索对应启动器，或选择渠道和 `Launcher.exe` | 启动或复用该安装的启动器 |
| TapTap、Epic Games 终末地 | 先从平台打开启动器，再搜索对应安装 | 由平台链接唤起启动器 |
| Steam 终末地 | 搜索已登记的 Steam 库，启动器留空 | 由 Steam 直接启动和更新 |

手动添加鹰角启动器时，终末地和明日方舟的客户端路径都可以留空。刷新设备时，插件会根据所选启动器自动识别两款游戏并填入路径。已有设备也可以清空路径，刷新或下次操作时会重新识别，保留设备和账号绑定。

自动搜索结合安装登记、协议和启动器在本机 `LocalLow` 下的配置读取与安装目录变更记录（`launcher.log`、`games*.log`）识别游戏。游戏可以放在其他目录或磁盘。刷新设备、开始托管或操作游戏前，插件会检查原客户端文件。文件已移走时，自动识别并保存同一启动器下该游戏的新位置。托管中不会切换已接管的客户端。

刷新时，如果原程序已消失，且启动器记录确认游戏已移除，插件只删除对应设备，保留启动器、渠道和另一款游戏的绑定。重新安装后刷新即可恢复设备，需要重新绑定账号。仅凭文件暂时缺失不会删除设备。

尚无可读记录时，普通启动器只在旧版默认目录有唯一候选时自动识别。也可以手动选择 `Arknights.exe` 或 `Endfield.exe`，并指定对应的 `Launcher.exe`。平台版本需要核对启动目标，若无法确认请先通过平台打开一次游戏，再重新搜索。

## 检查与更新

- 「检查启动器更新」打开或唤醒该启动器，只查看是否有自更新提示，不点击更新。「未见更新提示」只说明当前界面没有提示，无法据此确定服务器上的最新版本。
- 「更新启动器」仅在识别到启动器自身的更新提示后点击，随后等待新窗口出现。无需安装游戏，也不会选择或启动游戏。
- 「只更新终末地」与「只更新明日方舟」分别进入相应游戏，遇到启动器自身的更新提示会先处理。看到「开始游戏」后即停止，不会启动游戏。

TapTap 和 Epic 请先从平台打开启动器，再检查或更新。Steam 版由 Steam 负责更新。

以上操作通过框架的维护入口执行。游戏管理页在操作按钮下方显示 `ui.maintenance` 返回的状态，以及可识别的启动器版本和下载进度。取消操作会停止后续点击，启动器已经开始的下载仍可能继续。

使用 MaaEnd 时请先更新 MaaEnd 专项插件，旧版无法区分同一启动器下的两台设备。从只记录路径的旧配置升级时，仅自动迁移官服终末地安装。其他渠道请在「游戏管理」中重新添加并绑定。

仅支持能确认所属安装和窗口的交互式 Windows 会话。首次登录、协议与未知弹窗需要手动处理。操作期间请勿切换游戏、关闭启动器或移动安装目录。显示设置待恢复期间请保留本机用户数据。

区服、安装登记、平台链接与窗口识别移植自 [MaaEnd v3.8.0-beta.2 的 LaunchGamePC](https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/agent/go-service/pretask/launchgamepc/launchgamepc.go) 和 [GameLauncher](https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/assets/resource/pipeline/GameLauncher.json)，遵循 GNU AGPL v3。具体来源与改动见源码开头和 LICENSE。
