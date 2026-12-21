# B站视频下载器使用说明

适用程序：`bilibili_downloader.py`、`bilibili_gui.pyw`、`启动下载器.bat`。
适用环境：Windows 10 / Windows 11，Python 3.10 或更新版本。

## 一、安装、首次启动和更新

### 1. 解压程序

将下载器压缩包中的程序文件解压到同一个文件夹，例如 `D:\BiliDownloader\`：

```text
D:\BiliDownloader\
├─ bilibili_downloader.py     下载核心、命令行入口
├─ bilibili_gui.pyw           图形界面
└─ 启动下载器.bat             Windows 启动入口
```

**三个程序文件应放在同一级目录。**

### 2. 安装 Python 和下载依赖

- 需要 Python 3.10+，安装 Windows 版 Python 时建议启用 `Add Python to PATH`。可在 CMD 检查：`py --version`。
- 下载需要 `yt-dlp`。图形界面中点「登录 / 安装设置…」→「安装 / 更新 yt-dlp」即可。也可以在 CMD 运行：

  ```bat
  py -m pip install -U yt-dlp
  ```
- 合并分离的视频流和音频流需要 **FFmpeg 和 ffprobe**。GUI 提供「用 winget 安装 FFmpeg」按钮，或在 CMD 中运行：

  ```bat
  winget install --id Gyan.FFmpeg -e
  ```

  安装后重新打开 GUI / CMD，再执行 `ffmpeg -version` 和 `ffprobe -version` 检查。若系统没有 winget，可通过 https://ffmpeg.org/download.html 安装，并把包含 `ffmpeg.exe`、`ffprobe.exe` 的目录加入 PATH。

- GUI 基于 Python 自带的 `tkinter`，无需额外安装第三方 GUI 库。
- 如果没有 `py` 命令，可以尝试将命令中的 `py` 改为 `python`。

### 3. 启动 GUI

双击 `启动下载器.bat`，或者直接打开 `bilibili_gui.pyw`。第一次启动可在「登录 / 安装设置…」中检查 yt-dlp、FFmpeg 是否被检测到。

### 4. 从旧版更新

先退出正在运行的下载器，再解压新版本程序文件**覆盖同名程序文件**：`bilibili_downloader.py`、`bilibili_gui.pyw`、`启动下载器.bat`。不需要删除或重建已有数据目录。

**保留这些内容：** `download/`、`download-account/`、`download-list/`、`.bilibili_tasks/`、`.bilibili_session/`、每个下载文件夹中的 `.bilibili_download_index.json`、已有媒体、资料和评论 JSON。请勿仅为了更新程序而清空断点或 Cookie。

## 二、图形界面：从输入到下载

GUI 分为「下载什么」「下载选项」「登录 / 安装设置」「运行按钮及日志」几个区域。

### 1. 选择下载来源

| 页签 | 输入内容 | 下载范围与默认目录 |
| --- | --- | --- |
| **视频号 / 链接** | 一个或多个 BV/AV 号或 B站视频链接 | 普通视频，保存到 `download/`；一次粘贴多个自动提取、去重 |
| **TXT 批量** | 选择本地 `.txt` 文件 | 读取其中所有 AV/BV 号，保存到 `download/` |
| **UP 主全部投稿** | 纯数字 UID | 下载能枚举到的公开/可访问投稿，保存到 `download-account/用户昵称[UID]/` |
| **收藏夹 / 合集** | 收藏夹、UP 主合集 `season` 或视频列表 `series` 链接 | 保存到 `download-list/列表标题[列表ID]/` 等独立子目录 |

视频号输入框可以混合粘贴多个号或网址，不必特意制作 TXT。TXT 中也可以一行一个视频号、多个链接混排，程序会提取并去重。

**列表模式**接受 B站收藏夹 URL、UP 主合集 / 系列 URL，也接受 `ml` 开头的收藏夹 ID（命令行同样支持）。私密收藏夹或权限不足的条目可能无法获取；不可访问的列表条目会在日志及可用的清单中记录。

### 2. 选择模式

| 模式 | 实际行为 |
| --- | --- |
| **普通下载（默认）** | 依照文件类型、视频画质及「附加保存」勾选项处理 |
| **简单模式** | 仅下载默认最高可用画质的合并视频；文件名省略视频 ID 和画质；不保存其他附加资料 |
| **全量归档** | 所有受支持的画质 × 三种文件类型，同时尝试保存弹幕 XML、资料 JSON、封面和评论 |

简单模式和全量归档会禁用相互冲突的画质、文件类型、附加项选择；分 P 选择仍可以单独填写。命令行的 `--easymode` 与 `--hardmode` 也不能同时使用。

### 3. 文件类型、画质与附加项

**文件类型：**

- 「合并音视频（默认）」：输出包含声音的视频文件，通常需要 FFmpeg 合并视频流与音频流。
- 「仅视频（无声音）」：输出纯视频流，文件名包含 `_video`。
- 「仅音频（不转 MP3）」：保存原始音频流，文件名包含 `_audio`，不强制转换为 MP3。
- 「三种都下载」：分别保存合并文件、纯视频、纯音频。

**画质：**

- 「自动最高可用（默认）」：从当前能获取的格式中选最高可用画质；文件名不加画质标记。
- 「最高可用（文件名标注）」：对应 `highest`，文件名含 `_highest`。
- 「最高画质严格检查」：对应 `highest-strict`，要求核实 B站声明的最高档；不满足时跳过，而不是静默降级。
- 「最低可用」：对应 `lowest`。
- 固定档位：`8k`、`4k`、`2k`、`1080p60fps`、`1080phigh`、`1080p`、`720p`、`480p`、`360p`。
- 「全部画质」：对应 `all`，逐一尝试支持的画质档位；不存在或无权获取的档位会跳过。

**`2k` 仅在实际存在 1440P 视频流时选择**，不会把 1080P 冒充 2K。指定的档位不可用时程序不会擅自用更低档伪装为该档。

**附加保存（可组合勾选）：**

| 勾选项 | 实际保存内容 |
| --- | --- |
| 弹幕 XML | 当前分 P 的传统 B站 XML 弹幕，文件名包含 `_bulletcomm.xml` |
| 视频资料 JSON | 标题、简介、标签、UP 主资料、CID、分 P、发布时间及视频地址等，文件名包含 `_info.json` |
| 封面图片 | 视频封面，文件名包含 `_cover`；一个多 P 视频通常只保存一张共用封面 |
| 评论数据 | 主评论、楼中楼、置顶关系及评论明确关联的视频笔记，保存为 `_comments.json` |

**评论区用户头像、表情包、评论配图、笔记图片只保存 URL，不下载图片本体。** 评论和笔记不是另外生成 HTML，未来由 Reader 负责离线阅读和渲染。

### 4. 分 P

「分 P 选择」**留空表示下载所有分 P**；填写 `1,3,5` 表示只下载指定的第 1、3、5P。不存在的分 P 会在日志里提示。多 P 文件名会带 `_1P：当前P标题` 一类后缀。

### 5. 启动、停止与恢复

- **开始下载**：按当前页签和选项创建任务，下面的日志持续显示下载、跳过、错误与实际选择的画质信息。
- **停止任务**：中止当前执行的任务；任务进度保存在磁盘上。
- **恢复未完成任务**：从最近一条未完成任务继续，已保存的媒体逐项检查并尽量只补缺失项目。
- **打开视频文件夹 / 打开 UP 主文件夹 / 打开列表文件夹**：打开对应输出目录。
- **复制日志 / 清空日志**：只操作当前窗口显示的日志文本；不会删除下载数据。

## 三、命令行：全部下载方法

图形界面用户无需使用本节。需要批量脚本、精确命令或排障时，可在下载器文件夹的资源管理器地址栏输入 `cmd` 回车，再使用如下命令。

### 1. 单视频

```bat
py bilibili_downloader.py download BV1xx411c7mD
py bilibili_downloader.py download av170001
py bilibili_downloader.py download BV1xx411c7mD --quality 1080p
py bilibili_downloader.py download BV1xx411c7mD --P 1,3,5
py bilibili_downloader.py download BV1xx411c7mD --include bulletcomm info cover comments
```

支持 AV/BV 号，以及包含 AV/BV 号的 B站视频链接。默认最高可用画质、合并音视频、下载所有分 P，不勾选附加保存；输出 `download/`。

### 2. TXT 批量

例如 `ids.txt` 内容：

```text
BV1xx411c7mD
av170001
https://www.bilibili.com/video/BV1xx411c7mD
```

同一视频重复出现只归入一次任务。

```bat
py bilibili_downloader.py download-txt ids.txt
py bilibili_downloader.py download-txt ids.txt --include cover info comments
py bilibili_downloader.py download-txt "D:\Lists\my videos.txt" --quality 720p
```

相对文件名优先在下载器脚本目录寻找。输出 `download/`。

### 3. UP 主 UID

```bat
py bilibili_downloader.py download-user 123456
py bilibili_downloader.py download-user 123456 --type all --include all
py bilibili_downloader.py download-user 123456 --hardmode
```

尝试列出该 UID 可访问的全部投稿。输出到 `download-account/用户昵称[UID]/`。通常会保存用户资料快照和头像（资料发生变化时新增快照，不覆盖历史快照）；**简单模式不保存用户资料快照**。

### 4. 收藏夹 / 合集 / 视频列表

```bat
py bilibili_downloader.py download-list "https://space.bilibili.com/123/lists/456?type=season"
py bilibili_downloader.py download-list "https://www.bilibili.com/list/123?sid=456" --include comments
py bilibili_downloader.py download-list ml123456 --quality highest
```

具体能否识别取决于输入链接的 B站 URL 结构；不支持的链接会提示错误。结果保存到 `download-list/` 下单独的列表文件夹，并生成 `列表清单.json` 记录列表信息、获取到的视频 ID 和未能列为可下载视频的条目。

### 5. 可选参数速查

四个下载命令 `download`、`download-txt`、`download-user`、`download-list` 均支持这些参数：

| 参数 | 可选值 / 行为 |
| --- | --- |
| `--type` | `merged`（默认）、`video`、`audio`、`all` |
| `--quality` | `highest`、`highest-strict`、`lowest`、`8k`、`4k`、`2k`、`1080p60fps`、`1080phigh`、`1080p`、`720p`、`480p`、`360p`、`all`；不填自动最高 |
| `--include` | `bulletcomm`、`info`、`cover`、`comments`、`all`，可一次写多个，如 `--include info cover comments` |
| `--P` / `--p` | 只下载指定分 P，如 `--P 1,3,5`；不填全 P |
| `--easymode` | 简单模式：默认最高画质的合并视频，不下载附加资料，文件名省略 ID 和画质 |
| `--hardmode` | 全量归档：等价于 `--type all --quality all --include all` |

命令行可以在视频已下完后重新运行相同目标并增加附加项，例如只补弹幕、资料或评论；程序会检查已有媒体和可复用的附加文件。

查看实时参数列表：

```bat
py bilibili_downloader.py --help
py bilibili_downloader.py download --help
py bilibili_downloader.py download-list --help
```

## 四、文件保存位置、命名和去重

### 1. 输出目录

默认所有输出都放在**下载器脚本所在目录**，不随 CMD 当前工作目录变化：

```text
BiliDownloader/
├─ bilibili_downloader.py
├─ bilibili_gui.pyw
├─ 启动下载器.bat
├─ download/                         单视频和 TXT 批量
│  ├─ 视频标题[BV号].mp4
│  ├─ 视频标题[BV号]_bulletcomm.xml
│  ├─ 视频标题[BV号]_info.json
│  ├─ 视频标题[BV号]_cover.jpg
│  ├─ 视频标题[BV号]_comments.json
│  └─ .bilibili_download_index.json
├─ download-account/
│  └─ UP主昵称[UID]/
│     ├─ ...媒体和附加文件...
│     ├─ user-日期时间.json
│     ├─ avatar-日期时间.jpg
│     └─ .bilibili_download_index.json
├─ download-list/
│  └─ 列表标题[列表标识]/
│     ├─ 列表清单.json
│     └─ ...媒体和附加文件...
├─ .bilibili_tasks/                 下载任务断点
└─ .bilibili_session/
   └─ cookies.txt                  账号登录凭据（如已导入）
```

以上为示意；实际扩展名随视频格式、封面原格式以及分 P 数量变化。隐藏目录和索引不会妨碍正常播放，也不建议随意删除。

### 2. 媒体文件名

普通下载按「视频标题 + `[BV/AV号]` + 可选画质标记 + 可选媒体类型标记 + 可选分 P 标记」命名，例如：

```text
视频标题[BV1xx411c7mD].mp4
视频标题[BV1xx411c7mD]_1080p.mp4
视频标题[BV1xx411c7mD]_1080p_video.mp4
视频标题[BV1xx411c7mD]_1080p_audio.m4a
视频标题[BV1xx411c7mD]_1P：第一部分.mp4
视频标题[BV1xx411c7mD]_1080p_video_2P：第二部分.mp4
```

- 不显式指定画质：不添加画质标记；指定 `--quality`：添加对应标记。
- 纯视频追加 `_video`，纯音频追加 `_audio`；合并文件不额外加类型标记。
- 多 P 文件使用 `_数字P：该P标题`；单 P 无需该后缀。
- 简单模式省略视频号和画质，但依然保留必要的分 P 标记。不同视频同名时用 ` (2)` 等后缀避免覆盖。

### 3. 已有文件与重复运行

- 下载器保存 `.bilibili_download_index.json`，并检查磁盘上的实际媒体文件是否存在。
- 同一个视频的已完成画质、类型与分 P 尽量复用，不重复下载；仅缺失的视频流、音频流、附加资料会继续处理。
- 带视频 ID 的旧文件即使标题改了，也能尽量通过 ID 识别；简单模式因为文件名没有 ID，更依赖索引文件。
- `.part`、`.ytdl` 等临时文件不代表已下载成功。
- 如新近增加了「评论数据」勾选项，无需因此把已完成的视频重新下载一遍。

## 五、登录 Cookie 与权限

### 1. 未登录是否能下载？

可以尝试下载公开视频及匿名可访问的画质。是否需要登录、能获取哪些清晰度取决于 B站接口和视频权限；下载器不会强行获取账号无权访问的付费资源。

### 2. 导入 Cookie

在已登录 B站的浏览器里，使用可信方式导出 **Netscape 格式** `cookies.txt`，并在 GUI 进入「登录 / 安装设置…」→「导入 Netscape cookies.txt…」。或者执行：

```bat
py bilibili_downloader.py session set cookies.txt
```

程序将 Cookie 保存在 `.bilibili_session/cookies.txt`，后续任务可复用。Cookie 包含登录凭据，**不要把此文件、整个 `.bilibili_session/` 文件夹或 Cookie 原文发给别人或上传公开仓库**。

### 3. 查看、验证、清除登录

GUI 的「验证登录状态」会向 B站账号接口确认是否仍被认可。命令行提供：

```bat
py bilibili_downloader.py session status
py bilibili_downloader.py session verify
py bilibili_downloader.py session clear
```

- `status`：检查本地是否存在 Cookie，以及 `SESSDATA` 是否可用于 API 请求。
- `verify`：向 B站验证账号当前是否处于登录状态。
- `clear`：删除本地保存的 Cookie，之后以匿名状态运行。

Netscape Cookie 中会话到期时间为 `0` 时，不应自动认定为已过期：程序会正确识别此类会话 Cookie。真实已过期的凭据仍需要重新导出。

### 4. 过期 Cookie 自动切换匿名

- 每次启动下载任务（包括恢复任务），若存在已导入 Cookie，程序会优先验证登录状态。
- 若 B站明确返回未登录、`-101`，或本地有效 `SESSDATA` 已不存在，日志提醒 **`【登录状态已失效】` / `【自动切换】`**；本次任务随后尝试匿名下载公开视频，不再带过期 Cookie。
- **不会自行删除或覆盖本地 Cookie 文件**；下次任务仍会再检查。重新导入有效 Cookie 即可继续登录下载。
- 若登录验证只是网络故障，程序不会把它误报为过期；412/429 等风控也不会通过切匿名账号来绕过限制。
- 匿名模式不保证 1080P；以 B站实际返回的可用画质为准。
- **如果同时选择了评论归档**，过期 Cookie 下视频可继续尝试匿名下载，但评论会提示 `【评论未归档】` 并计为失败项，待重新登录后再补齐；不会悄悄把缺失评论写成完整档案。

## 六、评论与评论区关联笔记

在 GUI 勾选「评论数据」，或命令行使用 `--include comments`，每个视频归档到一份 `视频标题[BV号]_comments.json`。评论正文使用实际返回的文本；只抓**评论区明确嵌入或关联的视频笔记**，不会把这个视频所有公开笔记都抓下来。

### 1. 评论 JSON 的顶层

| 字段 | 含义 |
| --- | --- |
| `bvid` | 视频 BV 号 |
| `last_update` | 最近一次成功更新完成的北京时间，格式 `YYYY-MM-DD HH:MM:SS` |
| `pinned_rpid` | 置顶主评论 ID；没有则为 `null` |
| `counts` | `total`、`main`、`nested`、`video_notes` 数量 |
| `comments` | 主评论与楼中楼的扁平数组，按 `rpid` 唯一识别、合并 |
| `video_notes` | 仅与这些评论有关联的视频笔记详情 |

### 2. 每条评论的信息

每条记录主要包含：

- `rpid`：评论 ID；`type`：`main` 或 `nested`。
- `root`：所属主评论 ID，主评论为 `0`；`parent`：直接被回复的评论 ID，主评论为 `0`。
- `uid`、`name`、`avatar`、`level`：用户 UID、昵称、头像 URL、用户等级。
- `time`、`ip`、`likes`：北京时间、IP 属地（接口未提供时可能为 `null`）、点赞数。
- `body`：原始显示正文，保留换行、@ 文本、表情占位词、时间戳文字。
- `mentions`：B站接口识别出的 @ 用户 UID/昵称；未识别为有效提及的纯文本 @ 不会硬凑一个用户。
- `emotes`：表情占位词到表情图片 URL 的映射。
- `images`：评论配图 URL 列表（只存链接）。
- `links`：正文内能解析的视频链接，含目标 BV、地址、标题及显示文字。
- `note_cvids`：该评论实际关联的视频笔记 ID 列表。

**置顶只存 `pinned_rpid`，不在每条评论上重复保存置顶开关。** 楼中楼可通过 `root` / `parent` 还原完整回复层级。评论正文中的 `00:00` 时间点原样保存，未来由 Reader 解析。

### 3. 视频笔记的精简结构

正常可访问的视频笔记记录包含 `cvid`、`title` 和完整的 `content` 富文本数组。例如：

```json
{
  "cvid": "98765",
  "title": "示例笔记标题",
  "content": [
    {"insert": "示例正文", "attributes": {"bold": true}},
    {"insert": "\n"}
  ]
}
```

`content` 保存正文顺序及文字格式（粗体、下划线、删除线、颜色、字号、列表等），同时保留插入图片的 URL、位置和来源信息，以及视频时间标记、CID、分 P 等。图片与视频时间点都嵌在富文本结构中，不再在笔记对象内重复保存独立的 `images`、`timepoints` 数组；**普通评论的 `images` 数组仍用于保存评论配图 URL**。无法访问的笔记可保存 `cvid` 和 `unavailable: true`，后续重新尝试补全。

只处理评论实际关联的视频笔记；不会额外枚举全视频的公开笔记、下载评论或笔记图片，也不生成单独的评论 HTML。

### 4. 评论增量、断点及旧格式

- 评论分页处理中使用 `.bilibili_comment_progress/` 保存临时进度；未完成的半成品不会取代已经成功保存的正式 `_comments.json`。
- 成功完成后，按 `rpid` 合并新旧评论：更新已存在记录，补充新增记录，并保留以往归档但本次接口未返回的评论。
- 已采用精简评论结构的历史 `_comments.json` 可以继续增量更新。早期试验格式未提供自动迁移；若遇到不兼容格式提示，可先备份旧文件，再重新归档评论。
- 只有成功完成评论页及关联笔记处理，才会写入本次新的正式评论归档；遇到错误会留日志和可恢复进度。

## 七、弹幕 XML

勾选「弹幕 XML」或者 `--include bulletcomm` 后，针对每个分 P 保存一份 `_bulletcomm.xml`。使用 `https://comment.bilibili.com/{cid}.xml` 获取 XML 数据，必要时解压并检查 XML 格式后保存。

常见 `<d p="...">弹幕正文</d>` 会包含弹幕视频时间、滚动/顶部/底部显示模式、字号数值、颜色、发送时间、发送者哈希、弹幕 ID 等。文件能直接供后续 Reader 解析，下载器不会替换弹幕字号或自行补 UP 标识。

弹幕 XML 使用接口返回的字号、模式、颜色等原始数值，不会自行把显示字号换算成其他档位；它不包含独立的 UP 主身份标签。

## 八、断点恢复、限流与补缺

- 下载任务会在 `.bilibili_tasks/` 下记录目标视频列表、当前视频位置、所选参数与输出位置。**进度文件不包含 Cookie 凭据**。
- GUI 的「恢复未完成任务」或命令 `py bilibili_downloader.py resume` 会继续最近的未完成任务；可选传入特定任务编号。
- 恢复时依照存盘的媒体索引和实际文件检查缺失项目，完成的视频文件不会仅因中断而统一重下。
- 普通 HTTP 请求前有约 1～3 秒随机间隔、同视频不同分 P 之间约 2～5 秒、批量不同视频之间约 10～30 秒间隔。
- 检测到 HTTP 412 / 429 或 B站 API 明确风控信号（例如 -352 / -412）时，**立即中止整批并保存断点，不继续后续视频**。普通网络故障可有限重试；单个项目的普通失败会记录到日志，其他视频可继续。
- 有效登录凭据失效后的**匿名切换与风控停止是两套机制**，不会用切换 Cookie 的方式规避 412/429。

## 九、常见问题

**Q：双击没有界面，或显示找不到主程序？** 先检查三个程序文件是否放在同一目录；确认 Python 已正确安装，再双击 BAT 查看信息。在 CMD 中运行 `py bilibili_downloader.py --help` 可以直接检查核心能否启动。

**Q：日志提示缺少 yt-dlp？** 用「登录 / 安装设置…」安装，或运行 `py -m pip install -U yt-dlp`；安装时使用的 Python 与实际启动 GUI 的 Python 应相同。

**Q：视频下载了，但没有声音或 FFmpeg 报错？** 确认 `ffmpeg -version` 和 `ffprobe -version` 都可用；重新打开程序再运行。纯视频模式本来就是无声音的。

**Q：登录 Cookie 已导入，评论却返回 -101？** 点「验证登录状态」，需要时重新从登录的 B站账号导出 Netscape Cookie。检测到明确过期时会提示并切换匿名视频下载；评论仍需有效登录凭据补全。

**Q：匿名下载能拿到比失效 Cookie 更高的画质？** 程序会在明确过期时尝试匿名获取公开视频可用格式；实际画质取决于视频和访问权限。

**Q：任务被 412/429 停止？** 程序会保存当前位置，后续可用「恢复未完成任务」继续；不建议为了绕过风控频繁重新发起请求。

**Q：视频已经存在，想补弹幕/封面/评论怎么办？** 原目标重新运行，勾选所缺附加项；原有媒体会尽量识别并跳过。评论成功更新时会根据 ID 合并历史记录。

**Q：原来的视频和图片会被新版本删除吗？** 更新核心程序时不必清理任何归档目录、隐藏索引或进度目录。手动删除数据、Cookie 或索引会影响后续去重和恢复。

**Q：如何验证当前实际版本支持哪些命令？** `py bilibili_downloader.py --help`，再用 `py bilibili_downloader.py download --help` 等查看各子命令的选项。

## 十、版本更新记录

以下记录软件功能、修复和数据格式的实际变动。当前操作方法及输出结构以本手册前面各节为准。

### 第十四版 · 失效 Cookie 自动切换匿名下载

- 下载任务开始时，若已导入 Cookie，向 B站账号接口核验当前登录状态；没有 Cookie 时直接匿名下载。
- 登录明确失效（例如账号接口报告未登录或 `-101`）时，在日志中提示失效，并在本次任务中停止携带 Cookie，改为尝试匿名获取公开视频。
- 切换只作用于运行中的任务；不自动删除、覆盖 `.bilibili_session/cookies.txt`，再次导入有效 Cookie 后可恢复登录下载。
- 普通网络故障不当作 Cookie 过期；HTTP 412/429 和 API 风控信号继续按整批停止处理。
- 若任务要求保存评论而登录已失效，评论归档标记为未完成，避免将缺失评论写成完整数据。

### 第十三版 · 视频笔记字段精简

- 从 `video_notes` 的每篇笔记对象中取消额外生成的 `images` 和 `timepoints` 数组。
- 笔记的 `content` 继续保存完整富文本，包括图片插入节点、来源、原始顺序，以及视频时间标记、CID、分 P 等信息。
- 普通评论的 `images` 配图 URL 列表保留；评论与视频笔记通过 `note_cvids` 关联。

### 第十二版 · Netscape Cookie 登录修复

- 修复会话 Cookie 的到期时间为 `0` 时，登录凭据 `SESSDATA` 被错误过滤、造成评论 API 返回 `-101` 的问题。
- 区分会话 Cookie 和真正已过期的持久 Cookie，避免无条件接受失效凭据。
- 增加 GUI「验证登录状态」操作以及命令行 `session verify`，使用 B站账号接口检查当前登录是否有效。

### 第十一版 · 评论归档结构定稿

- 评论统一使用扁平 `comments` 数组，按 `rpid` 识别；使用 `type`、`root`、`parent` 还原主楼与楼中楼关系。
- 顶层只保留 `bvid`、`last_update`、`pinned_rpid`、`counts`、`comments`、`video_notes`；置顶 ID 不再在每条评论上重复标记。
- 每条评论精简为 UID、昵称、头像 URL、等级、北京时间、IP 属地、正文、@ 用户映射、表情 URL 映射、配图 URL、视频链接、关联笔记 ID 和点赞数等实际所需字段。
- 评论排序留给未来 Reader 处理；不保存冗余热度、用户装扮、VIP、认证、原始 API 响应或并行的重复结构。
- 关联视频笔记保留标题及结构化 `content`，不再同时重复保存原始 `detail` 和另一份解析后的 `content_blocks`。
- 不为早期尚未正式使用的试验评论结构引入自动迁移兼容层。

### 第十版 · 清理评论归档试验代码

- 清理第七至九版未投入使用的评论旧字段、旧排序参数与临时迁移处理，避免维持多套试验结构。
- 保留按时间遍历评论、关联笔记详情、评论分页断点、重复抓取时按 ID 合并以及只保存图片 URL 的工作流程。
- 保留视频、TXT、UID、收藏夹／合集四种下载入口和原有 GUI、画质、风控机制。

### 第九版 · 限定视频笔记抓取范围

- 移除按视频 ID 枚举整条视频公开笔记列表的方式。
- 只根据已抓取评论中的笔记关联字段识别 `cvid`，再请求这些 `cvid` 对应的笔记详情。
- 普通评论中提及的专栏链接不直接等同于嵌入视频笔记；不无关扩展笔记抓取范围。
- 保留笔记详情里的富文本、图片 URL 和视频时间点信息；不下载笔记图片。
- 笔记与评论分页各自使用断点，支持中断后补抓未完成详情。

### 第八版 · 评论采集改为数据优先

- 评论统一按时间遍历，取消额外的「按热度」抓取选项及 `_comments_hot.json` 输出；未来 Reader 可按时间、点赞数自行排序。
- 停止下载评论配图本体；用户头像、表情、评论配图统一只保留 URL。
- 首次引入公开视频笔记详情抓取和富文本保存；当时曾使用整条视频的公开笔记列表，随后在第九版收窄为仅关联笔记。
- 评论分页和笔记详情分别保留进度，避免接口异常直接丢失已获取的数据。

### 第七版 · 评论归档初版

- GUI 新增「评论数据」附加保存，命令行增加 `--include comments`；全量归档模式同时包含评论。
- 获取主评论、置顶评论和楼中楼，保存评论 ID、上下级关系、用户等级、发布时间、点赞、IP、正文和互动信息。
- 增加评论分页进度记录，成功完成后再更新正式 JSON；重复抓取时合并历史评论、保留本次接口不再返回的旧记录。
- 初版曾提供「按时间／按热度」及评论配图本地下载，随后在第八版移除这些做法。

### 第六版 · 收藏夹与合集下载

- 新增 GUI「收藏夹 / 合集」页签和命令 `download-list`。
- 支持 B站收藏夹（favorites）、UP 主合集（season）、视频列表（series）等入口及对应视频列表解析。
- 按列表建立独立 `download-list/` 子目录，保存 `列表清单.json`，记录已枚举视频及无法识别的条目。
- 允许同一列表再次运行时补齐新视频与缺失文件；列表任务也可在中断后恢复。

### 第五版 · 下载画质日志

- 下载日志增加实际选中的画质、分辨率、帧率和编码等信息，方便核对是否拿到了要求的文件。
- 保留画质、媒体类型与分 P 的已有文件检测和去重逻辑。

### 第四版 · 弹幕和输出修复

- 修复弹幕 XML 接口返回未声明压缩形式的原始 DEFLATE 时，被误认为损坏 XML 的问题。
- 支持识别并解压 DEFLATE、zlib、gzip 等响应，再进行 XML 格式校验后保存。
- 处理下载引擎输出模板与路径同时设置所产生的冗余提示。

### 第三版 · 请求间隔、风控与断点

- 为普通接口请求、同一视频分 P 和批量视频设置不同的随机间隔。
- 遇到 HTTP 412/429 或已识别的 API 风控信号时立即中止整批，不继续请求后续视频。
- 新增 `.bilibili_tasks/` 任务进度文件和跨重启恢复；恢复时按已下载文件和索引补齐缺失资源。
- GUI 增加「恢复未完成任务」操作。

### 第二版 · 图形界面

- 新增 Tkinter GUI 和 Windows BAT 启动入口；下载核心仍可直接从命令行使用。
- 可在 GUI 中输入单个或多个 BV/AV、选择 TXT 和 UP 主 UID，配置画质、媒体类型、分 P、附加资源及简单／全量模式。
- 增加日志显示、停止任务、打开输出目录，以及 Cookie 导入／清除和下载依赖安装入口。

### 第一版 · 基础下载器

- 提供 Python 命令行单视频、TXT 批量和按 UP 主 UID 下载三种入口。
- 支持多档画质选择、音视频合并／仅视频／仅音频／全部类型、分 P 下载、封面、视频资料 JSON 和弹幕 XML。
- 引入按视频号、画质、类型和分 P 的文件命名及已有文件检查；提供简单模式、全量归档模式和 Netscape Cookie 导入。
