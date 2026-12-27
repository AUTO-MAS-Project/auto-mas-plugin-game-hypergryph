<!-- auto-mas:i18n
{"display_name_i18n": {"zh_CN": "鹰角启动器", "zh_TW": "鷹角啟動器", "en": "Hypergryph Launcher", "de_DE": "Hypergryph Launcher", "ja": "Hypergryph ランチャー", "sv_SE": "Hypergryph Launcher"}, "description_i18n": {"zh_CN": "按发行渠道管理终末地的启动、更新与关闭。", "zh_TW": "依發行管道管理終末地的啟動、更新與關閉。", "en": "Manage startup, updates and shutdown for different Endfield distributions.", "de_DE": "Start, Updates und Beenden für verschiedene Endfield-Versionen verwalten.", "ja": "配信元ごとにエンドフィールドの起動、更新、終了を管理します。", "sv_SE": "Hantera start, uppdateringar och avstängning av olika utgåvor av Endfield."}, "tags_i18n": {"zh_CN": ["游戏适配"], "zh_TW": ["遊戲適配"], "en": ["Game adapter"], "de_DE": ["Spieladapter"], "ja": ["ゲームアダプター"], "sv_SE": ["Speladapter"]}}
-->

# 鹰角启动器游戏适配

在 Windows 的「游戏管理」中，每个《明日方舟：终末地》游戏实例只保存一个发行渠道。多服共存时，请分别添加各自的安装。MaaEnd 托管会沿用所绑定实例的渠道，账号无需再次选择。

| 发行渠道 | 添加方式 | 启动方式 |
| --- | --- | --- |
| 国服官服、B 服、国际服 | 搜索并导入对应渠道，或手动选择渠道及同一安装中的程序 | 启动或复用该安装的启动器 |
| TapTap、Epic Games | 手动选择渠道、客户端和对应的启动器 | 由平台链接唤起该安装的启动器 |
| Steam | 手动选择 Steam 和客户端，启动器留空 | 由 Steam 直接启动游戏，更新也由 Steam 管理 |

自动搜索先查安装登记，再查启动器协议。手动添加时，客户端选择 `Endfield.exe`，启动器选择 `Launcher.exe`。使用启动器的渠道需要客户端位于该启动器的 `games` 目录内。请先在对应平台完成安装和首次登录。启动器的「只更新游戏」操作在开始游戏前停止。

从只记录路径的旧配置升级时，仅自动迁移官服安装。其他渠道请在「游戏管理」中重新添加并绑定。

仅支持能确认所属安装和窗口的交互式 Windows 会话。首次登录、协议与未知弹窗需要手动处理。操作期间请勿切换游戏、关闭启动器或移动安装目录。显示设置待恢复期间请保留本机用户数据。

区服、安装登记、平台链接与窗口识别移植自 [MaaEnd v3.8.0-beta.2 的 LaunchGamePC](https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/agent/go-service/pretask/launchgamepc/launchgamepc.go) 和 [GameLauncher](https://github.com/MaaEnd/MaaEnd/blob/34b1d25928012d329b1233b3413a0e64b1282807/assets/resource/pipeline/GameLauncher.json)，遵循 GNU AGPL v3。具体来源与改动见源码开头和 LICENSE。
