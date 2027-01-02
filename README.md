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

自动搜索先从启动器配置中读取安装目录，只检查目录第一层的 `Endfield.exe` 和 `Arknights.exe`。自定义目录、中文目录和跨盘安装都可以识别。目录名、配置字段后缀和日志不用于判断游戏。渠道由安装登记、协议或平台标记确认，导入、启动和更新前还会检查程序签名。Steam 版使用 Steam 库与游戏清单。

刷新或托管前会优先核对新位置，即使旧副本还在，也会跟随同一启动器或 Steam 库中的唯一有效安装。旧游戏仍在运行时，请先关闭游戏再刷新。两款游戏分别检查，其中一款缺少文件不会阻止托管另一款。

同一目录包含两个客户端、同一游戏有多个位置，或已绑定的配置暂不可读时，插件会保留原设备，等待重新确认。确认客户端已移除或文件签名无效后，刷新会移除对应设备，保留启动器和另一款游戏。支持保留设备绑定的宿主可在重新发现游戏后恢复原绑定。

未找到启动器配置时，普通启动器只在旧版默认安装位置有唯一候选时自动识别。也可以手动选择客户端及对应的 `Launcher.exe`。平台版本需要核对启动目标，若无法确认请先通过平台打开一次游戏，再重新搜索。

## 启动、更新与关闭

在设备「更多」里选择「更新游戏」。1.0.6 起需要 AUTO-MAS 5.10.0-beta.6 或更高的 5.10 版本，beta.4 和 beta.5 继续使用 1.0.4。鹰角插件会按需先更新鹰角启动器，重新确认窗口后再选择设备对应的游戏。看到「开始游戏」或「Play」后即确认游戏已就绪，不会点击启动。手动检查或更新成功后，鹰角插件会请求关闭当前启动器窗口，是否驻留托盘由启动器设置决定。托管预更新会保留窗口供后续启动复用。游戏管理页仅在检查或更新期间显示进度面板。能从启动器画面识别有效百分比时显示进度条，否则只显示当前阶段。取消后停止后续点击，启动器已经开始的下载仍可能继续。

- 官服、B 服和国际服可直接打开或复用对应的鹰角启动器。鹰角启动器固定串行托管，旧配置里的并发开关也会关闭。共用启动器的两款游戏依次操作。跨渠道切换时，托管插件须先归还旧设备，再订阅新设备。
- TapTap 和 Epic 正式启动时由平台协议唤起。仅当已经打开且能确认专用鹰角启动器窗口时提供独立更新，避免预更新时自动进入游戏。
- Steam 在启动游戏时处理补丁，不提供独立更新。

手动操作和托管操作都由鹰角插件完成。鹰角插件使用宿主提供的 MFW 操作对应的鹰角启动器窗口，无需安装托管插件或 MaaEnd 脚本程序。关闭游戏时只请求目标游戏主窗口退出，不关闭启动器和其他游戏。请配套更新宿主和托管插件以使用设备菜单及托管预更新。

仅支持能确认所属安装和窗口的交互式 Windows 会话。首次登录、协议与未知弹窗需要手动处理。操作期间请勿切换游戏、关闭启动器或移动安装目录。显示设置待恢复期间请保留本机用户数据。

区服、安装登记、平台链接与窗口识别移植自 [MaaEnd v3.8.0-beta.2 的 LaunchGamePC](https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/agent/go-service/pretask/launchgamepc/launchgamepc.go) 和 [GameLauncher](https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/assets/resource/pipeline/GameLauncher.json)，遵循 GNU AGPL v3。具体来源与改动见源码开头和 LICENSE。
