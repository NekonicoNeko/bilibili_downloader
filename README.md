# B站下载器 · 第十四版

本版增加 **过期登录 Cookie 自动切换匿名下载**：开始任务时向 B站账号接口确认登录，若明确失效则在本次运行中不再向视频下载接口传 Cookie，日志显示提醒。第十四版评论与笔记的精简格式、GUI、视频下载、弹幕、限流和断点逻辑保留。

## 安装与更新

将 `bilibili_downloader(14).zip` 解压到原下载器目录，用其中的 `bilibili_downloader.py`、`bilibili_gui.pyw` 和 `启动下载器.bat` 覆盖旧程序文件。压缩包内程序文件名没有 `(14)`，可以直接运行；这与聊天交付所用的版本区分后缀不同。原来的视频、Cookie、视频下载记录无需清理。

双击 `启动下载器.bat`，勾选「附加保存 → 评论数据」即可生成评论 JSON。也可以用命令：

```bat
py bilibili_downloader.py download BV1xx411c7mD --include comments
```

**评论 JSON 继续采用第十一版的精简格式，未给未投入使用的第七～十版评论 JSON 做迁移兼容。** 如果目录里已经有第七～十版旧格式 `_comments.json`，请先自行备份移走，再重新抓取；程序检测到这些旧格式时不会覆盖。第十一、十二版的评论 JSON 可以继续用于正常增量更新；成功更新时会按第十四版精简笔记字段。已下载的视频不需要重下。

## 第十四版新增：登录 Cookie 过期后的自动匿名下载

- 启动 `download`、`download-txt`、`download-user`、`download-list` 或恢复任务时，如果此前导入过 Cookie，程序会向 `x/web-interface/nav` 验证登录状态（任务开始时一次）。**没有导入 Cookie 就保持原来的匿名下载，不额外验证。**
- 若 B站明确返回 `isLogin: false`、`-101` 或有效的 `SESSDATA` 已不存在，日志出现 `【登录状态已失效】` 和 `【自动切换】`，后续请求**不再携带任何 Cookie**，以匿名模式尝试下载公开视频。运行期间其他接口若返回明确的 `-101` 也会切换。
- 匿名模式是**仅本次任务生效**，不会删除、覆盖 `.bilibili_session/cookies.txt`，不会替你自动登录或更新账号凭据；重新导入有效 Cookie 即可恢复登录模式。
- 若账号仍有效，保留 Cookie 正常下载。若只是网络验证失败，不会擅自认定登录过期；遇到 412/429 仍**立即中止整批**，不会以匿名模式绕过风控。
- 匿名模式只能尝试获取 B站允许匿名访问的画质；**不能保证每个视频都能取得 1080P**。付费内容、私密收藏夹等仍需要对应权限。
- 若任务勾选「评论数据」，而 Cookie 已被判定失效，则视频仍继续按匿名方式尝试下载；评论将显示`【评论未归档】`并计入失败项，需重新导入有效 Cookie 后再运行补齐。不会把缺失评论当作已归档成功。
- 此检测每次新启动任务都会进行一次，但不额外轮询每条视频；运行中有明确 `-101` 时会触发切换。

## Cookie 登录错误 -101：延续第十二版修复

- Netscape 格式允许会话 Cookie 的到期时间为 `0`。旧版虽然成功导入，却可能在读取时把 `SESSDATA` 当作已经过期，导致评论接口返回 `-101：账号未登录`。
- 第十二版只把 `expires=0` 视作浏览器会话 Cookie；真正指定了过期日期且已过期的 Cookie 仍会过滤。已保存在 `.bilibili_session/cookies.txt` 中的会话 Cookie 可以在新版自动恢复，**通常不用重新导出**。
- GUI 点击「登录 / 安装设置… → 验证登录状态」可用 B站导航接口核验登录，结果写入主界面日志；没有确认成功前不建议运行整批评论任务。
- CMD 可执行 `py bilibili_downloader.py session status` 检查 API 请求是否能携带 `SESSDATA`，再执行 `py bilibili_downloader.py session verify` 核验服务器是否认可当前登录状态。
- 若验证仍出现 `-101`，重新在 **已登录小号** 的 Chrome 页面导出当前站点全部 Netscape Cookie，并在 GUI 重新导入，然后再次验证。
- 不会在日志中打印 Cookie 值；切勿上传或分享 `.bilibili_session` 文件夹及 `cookies.txt`。
- 已完成的视频与评论断点都不需要清理。

## 当前正式评论 JSON

每条视频一个 `视频标题[BV号]_comments.json`。正式文件的顶层只有：

- `bvid`：视频编号。
- `last_update`：最后一次成功完成抓取的北京时间，格式 `YYYY-MM-DD HH:MM:SS`。
- `pinned_rpid`：当前置顶评论 ID，若没有置顶则是 `null`。
- `counts`：`total`、`main`、`nested`、`video_notes` 四项计数。
- `comments`：全部可获取的主评论和楼中楼，使用 `rpid` 关联；二次抓取时按 ID 合并旧记录。
- `video_notes`：**仅**评论区明确关联的视频笔记，正文仅保存一份结构化富文本，不保存全视频公开笔记列表。

下面仅为示例（示例 ID 和 URL 不是真实数据）：

```json
{
  "bvid": "BVxxxxxxxxxx",
  "last_update": "2026-12-20 02:27:00",
  "pinned_rpid": "10001",
  "counts": {"total": 1, "main": 1, "nested": 0, "video_notes": 1},
  "comments": [
    {
      "rpid": "10001", "type": "main", "root": "0", "parent": "0",
      "uid": "1234", "name": "某用户", "avatar": "https://example.com/avatar.jpg", "level": 6,
      "time": "2026-12-20 02:20:00", "ip": "上海",
      "body": "@某用户 推荐这个 BVxxxxxxxxxx [doge] 01:23",
      "mentions": [{"uid": "5678", "name": "某用户"}],
      "emotes": {"[doge]": "https://example.com/doge.png"},
      "images": ["https://example.com/comment.png"],
      "links": [
        {"text": "BVxxxxxxxxxx", "title": "另一个视频的标题", "video_id": "BVxxxxxxxxxx", "url": "https://www.bilibili.com/video/BVxxxxxxxxxx"}
      ],
      "note_cvids": ["98765"],
      "likes": 256
    }
  ],
  "video_notes": [
    {
      "cvid": "98765", "title": "笔记标题",
      "content": [{"insert": "一段带格式的笔记正文"}]
    }
  ]
}
```

### 各种情况

- **普通主评论**：`type=main`、`root=0`、`parent=0`。
- **楼中楼**：`type=nested`；`root` 指向主楼，`parent` 指向直接回复的那条评论（可能是另一条楼中楼）。
- **置顶**：只使用顶层 `pinned_rpid`，没有每条评论的 `pinned` 字段。取消置顶后重新归档会更新。
- **正文里的 @、表情**：保留原始 `body` 以及 `mentions` 用户映射、`emotes` 表情占位词到 URL 映射，展示时由 Reader 识别原文位置。
- **视频链接**：从 `content.jump_url` 识别目标视频，保存正文占位词、标题、目标视频 ID 和 URL（能识别的字段）；**不下载目标视频**。正文里的 `00:00` 时间点原样保留，Reader 可自行解析。
- **配图和笔记卡片**：与正文分别保存成 `images` URL 列表和 `note_cvids`；不生成位置索引，也不下载评论、笔记、表情、头像图片。
- **视频笔记**：只在评论实际包含笔记卡片/关联 ID 时请求详情；`content` 是一份解析后的富文本结构，图片引用和视频时间标记都保留在其中，不再额外生成 `images` 或 `timepoints`。若公开笔记已无法访问，保留 `cvid` 和 `unavailable: true`，不编造正文。以后重新抓取时仍可再次尝试。
- **没有评论/没有笔记**：对应数组为 `[]`，计数为 0。

## 断点、更新和安全

- 抓取期间，`.bilibili_comment_progress` 下暂时保存分页与笔记断点；**它不是正式评论归档**，抓取成功后会清理。
- 只有评论页及关联笔记处理完，才写入新的正式评论 JSON；中途失败会保留旧 JSON 和断点，不把半成品覆盖成完整归档。
- 重复运行时按评论 ID 更新已存在评论、保留以前归档但现在未返回的评论，并补齐新增评论；用户可在未来 Reader 按点赞数或发布时间排序。
- 请求间隔和风控处理与第十版一致：普通请求约 1～3 秒，视频之间约 10～30 秒；识别 412/429 等风控信号时终止整个批次并保留任务。
- **第十四版完成的是本地模拟与静态检查，未完成真实 B站评论接口联网测试。** 接口结构可能变化，初次建议选评论不多且含一条笔记的公开视频验证。

## 其他命令

支持 `download`、`download-txt`、`download-user`、`download-list`、`resume`、`session set/status/clear`。画质、文件类型、分P及两种特殊模式仍可从图形界面操作。查看完整命令：

```bat
py bilibili_downloader.py --help
```
