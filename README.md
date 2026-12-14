# B站视频下载器：第五版（实际画质日志）

第五版只修改**下载日志显示**；延时、风控立即终止、断点恢复、去重、弹幕修复、Cookie、图形界面及原来的下载命令全部沿用第四版。

## 本次新增（2026-12-14）

- **自动最高画质**：下载开始前显示实际选择的视频画质档位（如 1080P 高码率、4K 超高清），不再只有「最高可用」四个字。
- **手动指定、全部画质模式**：统一显示真实选中的媒体流，包含画质、视频流 ID、分辨率、帧率、视频编码和音频编码，方便检查有没有选错档位。
- **纯音频/纯视频**：只报告实际涉及的流；音频模式不会编造一个视频分辨率。
- **缺失的元数据**：会显示「未提供」或者「未标明具体档位」，不会擅自将分辨率等同于高码率或 60 帧。
- **无额外 B站请求**：日志完全基于下载器已经获取并用于选流的 `yt-dlp` 格式信息，不修改原来的画质选择逻辑。

### 日志示例

以下是本地模拟测试使用的示例数据，并非已在 B站真实下载的视频：

```text
[1] BV1xx411c7mD：获取视频资料……
  P1/1：开头
    下载 merged（最高可用）……
      实际画质：4K 超高清 ｜ 视频流 ID：120
      实际分辨率：3840 × 2160 ｜ 帧率：60 FPS
      视频编码：HEVC/H.265（hev1.1.6.L153）
      音频编码：AAC（mp4a.40.2） ｜ 音频流 ID：30280
    完成：测试视频[BV1xx411c7mD].mp4
```

### 更新方法

把 `bilibili_downloader(5).zip` **解压到正在使用的下载器文件夹**，允许覆盖压缩包内的同名 `bilibili_downloader.py`、`bilibili_gui.pyw` 和 `启动下载器.bat`。使用原有 `启动下载器.bat` 即可，界面操作方式不变。

**不要删除** `download/`、`download-account/`、`.bilibili_session/`、`.bilibili_tasks/` 或已有的下载索引。视频、Cookie 和任务断点都保留。压缩包内部仍然使用**不带版本号的标准程序文件名**，这是保证界面能正确调用后端脚本所必需的。

若视频因为去重已被跳过，程序不会再次访问媒体接口核对它的实际画质，因此不会为该文件生成新的画质详情日志；新增的日志出现在**真正开始下载媒体流时**。

本地通过 7 组模拟运行检查，包含自动最高、指定画质、全部画质、纯音频、简单模式、元数据缺失与小数帧率；脚本完成语法和 CLI 帮助测试。**尚未完成 Windows 环境的真实 B站联网回归测试。**

---

## 第四版及此前的完整使用说明（以下保留原文作参考）

# B站视频下载器：第四版（弹幕修复）

**第四版修复了实际使用时出现的两条日志：`--paths is ignored since an absolute path is given in output template` 和 `弹幕保存失败：not well-formed (invalid token): line 1, column 1`。**

## 本次修复（2026-12-14）

1. **弹幕 XML 自动解压**：B站 `comment.bilibili.com/{cid}.xml` 接口可能返回未标注压缩方式的原始 DEFLATE 字节流。第四版自动识别并解压 DEFLATE、zlib、gzip，也支持原本就是 XML 的响应，再检查 XML 根节点有效才保存，避免把压缩内容误判成损坏 XML。
2. **异常响应保护**：若接口返回 JSON 错误、HTML 网页或验证页面，不会误存为 `.xml`。明确的限流、访问验证、-352 / -412 / -401 / 412 / 429 会立即中止整批任务、保存原有任务断点。
3. **删除 yt-dlp 多余路径设置**：绝对输出文件模板已指定了保存目录，删除重复的 `paths.home`，避免 `--paths is ignored...` 警告，文件保存位置与命名规则不变。
4. **第三版所有功能保留**：视频间隔随机 10～30 秒、各请求前随机 1～3 秒、分P间隔 2～5 秒、限流立即终止、跨重启断点续传、GUI、画质/格式/弹幕/资料/封面等不变。第三版 `.bilibili_tasks` 的任务记录可继续使用，**无需重登或重新导入 Cookie**。

### 更新和补救已经下载的视频

- 解压 `bilibili_downloader(4).zip` 到原来的下载器文件夹，覆盖压缩包内同名程序文件，不要删除 `download/`、`download-account/`、`.bilibili_session/`、`.bilibili_tasks/` 或索引文件。
- 如果先前**视频已经成功下载但弹幕失败**，打开图形界面，使用原来的视频号/UID和画质选项，再勾选 **弹幕 XML** 重新执行：已经完成的视频会依原有去重规则跳过，缺失的弹幕会重新尝试保存。
- 如果先前是在限流/风控时停止，使用原有的「恢复未完成任务」按钮；**遇到 412/429 时不要立即反复恢复**。
- 弹幕接口提供的是**当前实时弹幕池**，不是完整历史弹幕归档；本次未改变弹幕获取范围。
- 这版完成了代码语法检查和本地模拟测试（原始 XML / 原始 DEFLATE / zlib / gzip、非 XML 响应、JSON 风控、弹幕去重），尚未在你的 Windows 电脑上做真实 B站联网回归测试。

---

# B 站视频下载器：图形界面版（第三版）

**第三版更新了下载核心和图形界面：视频间隔 10～30 秒、风控立即终止，以及跨重启可恢复的任务进度。原有下载命令与操作界面继续保留。**

## 第三版重点更新（2026-12-14）

**1. 更慢的视频间隔。** 批量下载每条视频之间，随机等待 **10～30 秒**（包括 UID 下载、TXT 下载、界面一次粘贴多个视频）。普通网络请求前仍随机等待 1～3 秒；同一视频不同分 P 之间仍为 2～5 秒。视频不是每 10 秒就一定开始下一条：下载本身也要时间。

**2. 412 / 429 / 风控立即停止整批任务。** 遇到 HTTP 412、HTTP 429、B站 API -352 / -412 等风控信号，立即中止，不重复尝试这次受限请求、不继续后面的视频。账号登录权限异常（如 -401）也会为了安全而停止。非风控的普通超时仍有限次重试。不是任何报错都要终止整批。

**3. 自动保存断点。** 新增 `.bilibili_tasks\`，保存任务的 AV/BV 列表、当前序号、正在处理的 P/画质/媒体类型、原始选项和输出目录。JSON 采用临时文件替换，尽量避免异常退出损坏记录。这里**不保存 Cookie**；登录文件仍在 `.bilibili_session\`。

**4. 点按钮接着下。** 下次启动图形界面，会显示最近一个尚未完成的任务，点击 **「恢复未完成任务」** 即可按保存的选项继续，不必再次粘贴视频号。临时 TXT 已被自动删除也可以恢复。触发限流后的恢复需要你主动确认，**程序不会在后台自动重试**。CLI 可用 `py bilibili_downloader.py resume`。

**5. 恢复当前视频时逐项补缺。** 假如同一个视频的合并文件已经保存、纯视频尚未完成，恢复任务时会检查画质和类型，补缺而不是重新下载已有文件。正常新任务的原有去重规则不变。也修复了 `--hardmode` / `--include all` 某些情况下附加文件组合未展开的问题。

**6. 更新旧版的方法。** 把 `bilibili_downloader(3).zip` 解压到旧程序所在文件夹，允许覆盖包内的 `bilibili_downloader.py`、`bilibili_gui.pyw`、`启动下载器.bat`。**不要删除**已有的 `download\`、`download-account\`、`.bilibili_download_index.json`、`.bilibili_session\`，也不用重新导入 Cookie。新版产生 `.bilibili_tasks\`，之后也不要随便删除它。压缩包内部使用**不带版本号的标准脚本文件名**，否则 GUI 找不到后端。

**额外说明：** 如果刚开始读取 UP 主资料或枚举投稿列表、还没得到完整视频清单时就被 412 拦下，尚无明确的视频位置可记录；此时任务仍会立即停止，之后重新开始该 UID 任务即可。过往第二版执行的任务并没有 `.bilibili_tasks` 记录，不能凭空恢复精确位置，但已有视频和索引仍保留。最终仍要在你的 Windows 电脑上实际联网验证，模拟测试不能保证完全规避平台限制。

---

## 一、最简单的使用方法

1. 下载 `bilibili_downloader(3).zip`，**解压整个压缩包到一个文件夹**，不要只单独解压前端文件。
2. 电脑需要已安装 Python 3.10 或更新版本（Windows 安装 Python 时建议勾选 Add Python to PATH）。
3. **双击 `启动下载器.bat`** 打开界面；也可以直接双击 `bilibili_gui.pyw`。无需每次手动输入下载命令。
4. 首次使用时，点击界面左下方的「登录 / 安装设置…」，用按钮安装/更新 `yt-dlp` 和 FFmpeg。如果已经安装，界面会显示“已安装/已检测到”。
5. 在「视频号 / 链接」页签粘贴 BV/AV 号或 B 站视频链接，也可以**一次粘贴多个**，程序会自动生成临时批量列表并去重。
6. 选择画质、文件类型和附加资料，点击「开始下载」。下载情况会显示在窗口底部的日志里。

视频输出到界面所在文件夹的 `download\`；UP 主归档输出到 `download-account\用户昵称[UID]\`。
窗口右下方有打开这两个文件夹的按钮。

如果双击没有出现窗口，请确认已经安装 Python 和 tkinter，并尝试双击 `启动下载器.bat` 查看是否有报错。

## 二、图形界面包含的功能

| 位置 | 功能 |
|---|---|
| 视频号 / 链接 | 一个或多个 BV/AV 视频，自动处理分 P，多视频自动去重 |
| TXT 批量 | 点「浏览…」选择本地 TXT，无需在命令行输入文件名 |
| UP 主全部投稿 | 填入数字 UID，下载能枚举到的投稿、保存用户资料快照，已完成项不重复下载 |
| 普通下载 | 按下面的画质、类型和勾选的附加内容处理 |
| 简单模式 | 最高可用画质，合并音视频，文件名不包含视频 ID 或画质，不保存其他资料；分 P 后缀保留 |
| 全量归档 | 所有支持画质、三种媒体文件、弹幕 / 视频资料 / 封面一起处理 |
| 文件类型 | 合并音视频 / 仅视频 / 仅音频 / 三种都下载 |
| 视频画质 | 自动最高、最高严格检查、最低、8K、4K、2K、1080P 等、全部画质 |
| 附加保存 | 弹幕 XML / 资料 JSON / 视频封面，可自由组合 |
| 分 P 选择 | 留空代表全部；填写 `1,3,5` 代表只下载指定 P |
| 登录 / 安装设置 | 导入或清除 Netscape cookies.txt；安装/更新 yt-dlp、FFmpeg |
| 恢复未完成任务 | 读取磁盘里的最近一次中断记录，从中断视频逐项补缺后继续 |
| 运行日志 | 查看下载、跳过、失败及重试信息；支持复制日志 |
| 停止任务 | 终止正在运行的下载任务；进度已随任务保存，可点击「恢复未完成任务」补缺 |

**画质说明：** 没有普遍适用的独立 2K 档位；只有真实存在 1440P 视频流时才选用 `2k`。严格最高画质无法验证权限时跳过，不擅自降级。部分清晰度需要登录或大会员权限。

**Cookie 说明：** 只能导入 Netscape 格式的 cookies.txt；登录文件属于私密凭据，保存在 `.bilibili_session\`，请勿公开分享这个文件夹。导入 Cookie 不保证账号登录状态一定有效。

**依赖说明：** GUI 仅使用 Python 自带的 tkinter；实际下载仍然需要 `yt-dlp`，合并 DASH 音视频还需要 `ffmpeg` 与 `ffprobe`。界面的安装按钮需要网络连接；FFmpeg 自动安装按钮在 Windows 上依赖 winget。安装 FFmpeg 之后可能需要重新打开界面才能识别新 PATH。若无法使用 winget，可从 https://ffmpeg.org/download.html 手动安装。

**兼容说明：** 图形界面运行时通过子进程调用 `bilibili_downloader.py`；第三版在原脚本的基础上修改限流/断点逻辑，保留原有下载、去重、资料快照等功能。原命令行用法依然可以用。

## 三、这次的本地测试

- 图形界面已在模拟桌面中成功打开；检查了设置窗口、模式切换和选项禁用状态。
- 所有画质/类型/模式相关的命令参数已通过后端 `argparse` 解析测试。
- 已用模拟子进程验证：输出日志、任务完成后恢复按钮、停止运行任务。
- 已用模拟下载任务验证：粘贴多个 ID 后生成临时 TXT、自动去重、正确向后端传参、任务结束删除临时 TXT。
- **没有进行真实 B 站联网下载测试**，下载成功率仍受网站接口、下载环境、登录权限等条件影响。

---

# 原版命令行使用说明（保留，供需要高级操作时查阅）

# B 站视频批量下载器使用说明

文件：`bilibili_downloader.py`。适用 Windows 10 / Windows 11，Python 3.10 或以上版本。

## 一、安装（只需第一次做）

1. 把 `bilibili_downloader.py` 放进一个专门的文件夹，例如 `D:\BiliDownloader\`。
2. 在这个文件夹的资源管理器地址栏输入 `cmd`，按回车，打开命令提示符。
3. 确认 Python：

   ```bat
   py --version
   ```

4. 安装并更新下载引擎：

   ```bat
   py -m pip install -U yt-dlp
   ```

5. 安装 FFmpeg。推荐通过 Windows 的 `winget`：

   ```bat
   winget install Gyan.FFmpeg
   ```

   安装后**关闭并重新打开**命令提示符，再测试：

   ```bat
   ffmpeg -version
   ffprobe -version
   ```

   若 `winget` 不可用，也可以从 [FFmpeg 官网](https://ffmpeg.org/download.html) 进入 Windows 发行版下载页，解压并把含 `ffmpeg.exe`、`ffprobe.exe` 的 `bin` 文件夹加入系统 PATH。

6. 查看帮助：

   ```bat
   py bilibili_downloader.py --help
   py bilibili_downloader.py download --help
   ```

如果 `py` 不存在，试试把上述命令中的 `py` 改成 `python`。

## 二、下载命令

### 单视频

```bat
py bilibili_downloader.py download BV1xx411c7mD
py bilibili_downloader.py download av170001
py bilibili_downloader.py download BV1xx411c7mD --quality 1080p
py bilibili_downloader.py download BV1xx411c7mD --P 1,3,5
```

默认下载**所有分 P、最高可用画质、音视频合并**，文件保存在 `download\`。

### TXT 批量

把 `ids.txt` 放到脚本同一个文件夹，里面可以每行写一个 AV/BV 号，也能包含多个视频网页链接；自动识别、去重。

```bat
py bilibili_downloader.py download-txt ids.txt
py bilibili_downloader.py download-txt ids.txt --quality 1080p --include info cover
```

输出目录：`download\`。

### 按 UID 归档 UP 主视频

```bat
py bilibili_downloader.py download-user 123456
py bilibili_downloader.py download-user 123456 --type all --include all
py bilibili_downloader.py download-user 123456 --hardmode
```

输出目录：`download-account\用户昵称[123456]\`。程序会尝试列出可访问的全部投稿，包含可被列出并展开的合集。

**UID 模式与普通下载的去重规则不同**：它会检查所要求的每种媒体文件是否已经存在，已经完整保存的不重下，缺少的类型才补齐。每个文件夹都会保存 `.bilibili_download_index.json`，请保留它，以便 `--easymode` 不含 ID 时也能识别已经下过的视频。

## 三、可选参数

### `--type`

| 参数 | 效果 |
| --- | --- |
| 不填 / `merged` | 合并视频+音频（默认） |
| `video` | 只保留视频流，文件名带 `_video` |
| `audio` | 只保留原始音频流，文件名带 `_audio`；**不会转 MP3** |
| `all` | 合并文件、视频流、原始音频流各保存一份 |

如果老视频只提供合并好的流，脚本不会把含声音的视频误称为“纯视频”。

### `--quality`

支持：`highest`、`highest-strict`、`lowest`、`8k`、`4k`、`2k`、`1080p60fps`、`1080phigh`、`1080p`、`720p`、`480p`、`360p`、`all`。

- 不填：选当前账号权限下最高可用画质，文件名不加画质后缀。
- 显式填写：文件名加 `_<画质>` 后缀，例如 `_1080p`、`_highest`。
- `highest-strict`：另外查询 B 站播放接口声明的最高画质；无法核实或没有权限时**跳过，不降级**。
- 特定画质不可用时直接跳过，不自动换成更低档位。
- `all`：逐档下载所有支持的画质；不可用的档位跳过。
- **特别提醒：B 站没有普遍适用的独立 2K 画质代码。** `2k` 只会选择实际存在的 1440P 流，绝不将 1080P 冒充为 2K。绝大多数视频可能提示找不到此档。
- 部分高清档位需要登录、大会员资格，脚本不会绕过网站权限。

### `--include`

按需添加，默认不保存附加内容：

```bat
py bilibili_downloader.py download BV1xx411c7mD --include bulletcomm
py bilibili_downloader.py download BV1xx411c7mD --include info cover
py bilibili_downloader.py download BV1xx411c7mD --include all
```

- `bulletcomm`：当前 P 的弹幕 XML。
- `info`：发布时刻、视频简介、标签等 JSON。
- `cover`：视频封面，文件名包含 `_cover`。分 P 视频共享一张总封面。
- `all`：以上三个都保存。

### `--P`

```bat
py bilibili_downloader.py download BV1xx411c7mD --P 1,3,5
```

只下载指定分 P，不存在的 P 会单独提示。未填写时下载所有 P。

分 P 文件名保留数字与标题，**例如**：

```text
视频标题[BV1xx411c7mD]_1P：开场.mp4
视频标题[BV1xx411c7mD]_1080p_video_2P：第二集.mp4
```

### `--easymode` 与 `--hardmode`

```bat
py bilibili_downloader.py download-user 123456 --easymode
py bilibili_downloader.py download-user 123456 --hardmode
```

- `--easymode`：仅最高可用画质的合并视频；文件名**去掉 ID 与画质**；不下载用户资料或附加文件；**分 P 后缀仍然保留**。如遇不同视频同名，追加 ` (2)` 避免覆盖。
- `--hardmode`：等同于 `--type all --quality all --include all`。
- 两者不能同时使用，同时指定时立即报错退出。

## 四、登录 Cookie（可选）

未登录也能下载部分公开视频；需要自己的登录状态时，可以导出浏览器 Cookie 到 **Netscape 格式**的 `cookies.txt`，并执行：

```bat
py bilibili_downloader.py session set cookies.txt
py bilibili_downloader.py session status
py bilibili_downloader.py session clear
```

`set` 只导入 Netscape 格式；它把 Cookie 存在脚本旁的 `.bilibili_session\cookies.txt` 中，供后续运行读取。**这相当于登录凭据，不能发给其他人、上传到网盘公开分享或提交到 GitHub。**

登录状态失效时，可以重新导出并执行 `session set`。

## 五、文件去重与中断恢复

- 一般单视频、TXT 下载：以实际保存的 AV/BV 号、分 P、画质识别已有文件；对应画质已有完整文件时，跳过这一 P 的同档下载。
- UID 下载：按**画质 × 文件类型 × 分 P**补齐缺失媒体，完成的文件不重复下载。
- `.part`、`.ytdl` 等临时文件不作为成功记录。第三版把进度持久化到 `.bilibili_tasks`，中途停止后可用按钮恢复；恢复时逐项补齐当前视频的缺失文件。
- `--include` 附加资源独立检查；更改画质不必把弹幕、封面重复下载。
- 用户快照：保存 `user-时间戳.json` 和 `avatar-时间戳.扩展名`；昵称、简介、头像地址、投稿数任一变化时生成新的时间戳快照，不覆盖历史资料。`--easymode` 不生成快照。
- 当视频标题发生变化时，有 ID 的旧文件仍可通过 ID 检测并跳过；`--easymode` 依赖隐藏索引文件，切勿随意删掉。

## 六、注意事项

- 这是一个**需要联网的下载程序**。B站接口随时可能变化，下载依赖维护中的 `yt-dlp`。遇到提取失败，可尝试 `py -m pip install -U yt-dlp`。
- 普通 HTTP 请求前随机延时 1～3 秒；批量视频之间随机延时 **10～30 秒**；分 P 之间 2～5 秒。**HTTP 412/429、部分接口风控/认证异常会立即终止整个批次且不重试**；其他短暂网络失败仍有上限重试。延时不能保证账号绝对不会触发 B 站访问限制。
- 极旧 FLV 多片段、互动视频、特殊版权视频和会员专属内容可能无法完整适配；程序会报告失败，而不是无声生成错误文件。
- 特别长的文件名、过深的 Windows 文件夹路径可能触发系统路径长度限制，建议放在 `D:\BiliDownloader\` 等短目录下。
- 使用脚本下载时，请遵守平台规则并尊重内容作者的版权。

## 七、版本验证情况

第三版通过 Python 语法检查、命令行帮助检查、图形界面启动及模拟测试：包含 HTTP 412/429 立即终止、不重复请求、断点位置落盘、恢复时仅补当前视频缺失文件、GUI 恢复按钮、参数兼容性。

**尚未进行真实 B 站联网下载验证**（构建环境无法访问 B 站，也未安装可在线验证的 yt-dlp）。使用者需要按照上面的安装步骤在 Windows 本地进行首次实际下载。若首次运行报错，可把完整报错和使用的命令发回以便定位。
