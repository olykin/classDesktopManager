# classDesktopManager 课程联动

这个插件把 [ClassIsland](https://github.com/ClassIsland/ClassIsland) 的**当前课程**同步给 [classDesktopManager](https://github.com/olykin/classDesktopManager)。老师上「数学」课时，新出现在桌面或下载文件夹里的文件会优先建议归档到「数学」文件夹。

## 它做了什么

- 订阅 ClassIsland 的上课、课间、放学和状态变化事件；
- 把这些信息写进 `%APPDATA%\classDesktopManager\classisland.json`（另外每 10 秒心跳更新一次），并带上插件自身版本 `pluginVersion` 和安装目录 `pluginDir`，主程序靠它们判断插件要不要更新；
- classDesktopManager 读到这个文件后，会把当前课程作为归档的优先建议，也可以设成上课时自动归档。

## 安装

- 在 ClassIsland 插件商店里搜索「classDesktopManager 课程联动」安装；或
- 从 [Release](https://github.com/olykin/classDesktopManager/releases/tag/1.1.0.0) 下载 `ClassDesktopManagerBridge.cipx`，在 ClassIsland 的「插件」页导入后重启。

## 在 classDesktopManager 里开启

1. 装好本插件并重启 ClassIsland；
2. 打开 classDesktopManager 的「设置 → 课程联动」，勾选「按当前课程建议归档科目」（默认关闭）；
3. 需要的话，再勾选「上课时直接归档到对应科目文件夹，不再弹气泡」；
4. 卡片下方显示「当前课程：数学（OnClass）」就说明连上了，也可以点「刷新状态」复查。

## 插件设置页

插件在 ClassIsland 的「设置」窗口里有一个单独的「classDesktopManager 课程联动」设置页（在外部插件分类下），里面是两项设置：

| 设置项 | 作用 | 写进状态文件的字段 |
| --- | --- | --- |
| 不启用课程归档的课程 | 勾选当前档案里的科目；这些科目上课时，classDesktopManager 不会自动把文件归档到科目文件夹 | `excludedSubjects`（科目名字符串数组） |
| 自动一键归档时间 | `HH:mm` 格式的每日时间点，留空表示关闭 | `autoArchiveTime`（`"HH:mm"` 或 `""`） |

设置保存在 ClassIsland 数据目录的 `Config/Plugins/olykin.classdesktopmanager/settings.json`，重启 ClassIsland 后还在。点「保存设置」后，插件会马上刷新一次状态文件。

## 注意

- 状态文件只在本机读写，不联网；
- ClassIsland 没运行，或超过 60 秒没有更新时，classDesktopManager 会忽略课程信息；
- 课程名要和 classDesktopManager 里的科目文件夹名对得上，比如「数学」。

## 许可证

GPL-3.0-or-later。
