#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bilibili batch downloader. Python 3.10+; yt-dlp and ffmpeg required.

All paths are relative to this .py file, not to the current working directory.
Use `python bilibili_downloader.py --help` for commands.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import datetime as dt
import http.cookiejar
import json
import os
import random
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parent
DOWNLOAD = ROOT / 'download'
ACCOUNT_DOWNLOAD = ROOT / 'download-account'
LIST_DOWNLOAD = ROOT / 'download-list'
COOKIE_DIR = ROOT / '.bilibili_session'
COOKIE_FILE = COOKIE_DIR / 'cookies.txt'

# Active only for this process. Keep the user's Cookie file untouched so a
# subsequent session import/verification can restore account access.
RUNTIME_ANONYMOUS = False
TASK_DIR = ROOT / '.bilibili_tasks'

VIDEO_ID_RE = re.compile(r'(?i)(?<![a-zA-Z0-9])(?:BV[0-9a-zA-Z]{10}|av\d+)(?![a-zA-Z0-9])')
BV_RE = re.compile(r'(?i)^bv[0-9a-zA-Z]{10}$')
AV_RE = re.compile(r'(?i)^av\d+$')
MEDIA_EXT = {'.mp4', '.mkv', '.webm', '.flv', '.mov', '.m4a', '.mp3', '.aac',
             '.opus', '.ogg', '.wav', '.mka', '.ts', '.3gp', '.m4v'}
TEMP_SUFFIXES = ('.part', '.ytdl', '.temp', '.tmp', '.aria2')
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
HEADERS = {
    'User-Agent': USER_AGENT,
    'Referer': 'https://www.bilibili.com/',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
}

# Bilibili DASH qn identifiers; HDR/Dolby are intentionally not in --quality all.
QUALITY_IDS: dict[str, set[int]] = {
    '8k': {127}, '4k': {120},
    '1080p60fps': {116}, '1080phigh': {112}, '1080p': {80},
    '720p': {64, 48, 74}, '480p': {32}, '360p': {16, 15},
}
QUALITY_ALL = ['8k', '4k', '2k', '1080p60fps', '1080phigh', '1080p',
               '720p', '480p', '360p']
QUALITY_CHOICES = ['highest', 'highest-strict', 'lowest', *QUALITY_ALL, 'all']
TYPE_CHOICES = ['merged', 'video', 'audio', 'all']
INCLUDE_CHOICES = ['bulletcomm', 'info', 'cover', 'comments', 'all']


class AppError(Exception):
    pass


class RateLimited(AppError):
    """Fatal platform rate-limit event; never retry or continue the batch."""


# yt-dlp may wrap the initial HTTP exception in a DownloadError. The flag
# remains set so wrapping cannot turn a 412 into an ordinary retry.
RATE_LIMIT_REASON: str | None = None


def is_rate_limited(exc: BaseException | str) -> bool:
    msg = str(exc).lower()
    if re.search(r'(?:http(?:\s+error)?\s*[:=]?\s*|status\s*[:=]\s*)(?:412|429)\b', msg):
        return True
    if re.search(r'(?:api\s+code|code)\s*[:=]\s*-?(?:412|352|401|429)\b', msg):
        return True
    if re.search(r'(?<!\d)-(?:412|352|401)(?!\d)', msg):
        return True
    return any(word in msg for word in (
        'request is blocked by server', 'blocked by server (412)',
        'too many requests', 'rate limit', 'rate-limit',
        'you have exceeded the rate limit', '风控', '访问过于频繁',
        '请求过于频繁', '触发安全验证', '访问受限', '稍后再试',
        'risk control', 'intercepted (-412)',
    ))


def trip_rate_limit(reason: BaseException | str) -> None:
    global RATE_LIMIT_REASON
    if RATE_LIMIT_REASON is None:
        RATE_LIMIT_REASON = str(reason)[:500]


def check_rate_limit() -> None:
    if RATE_LIMIT_REASON is not None:
        raise RateLimited(RATE_LIMIT_REASON)


@dataclass(frozen=True)
class Part:
    number: int
    title: str
    cid: int


def say(message: str) -> None:
    print(message, flush=True)


def sleep_request() -> None:
    time.sleep(random.uniform(1, 3))


def sleep_between() -> None:
    seconds = random.uniform(10, 30)
    say(f'  视频间隔：随机等待 {seconds:.1f} 秒……')
    time.sleep(seconds)


def sleep_between_parts() -> None:
    time.sleep(random.uniform(2, 5))


def run_retry(func: Callable[[], Any], description: str) -> Any:
    """Retry non-risk network faults only. 412/429/-352 stop immediately."""
    for attempt in range(3):
        check_rate_limit()
        try:
            result = func()
            check_rate_limit()
            return result
        except (KeyboardInterrupt, RateLimited):
            raise
        except Exception as exc:
            if is_rate_limited(exc):
                trip_rate_limit(exc)
            check_rate_limit()
            if attempt == 2:
                raise AppError(f'{description}失败：{exc}') from exc
            seconds = 2 * (attempt + 1) + random.uniform(0, 2)
            say(f'  {description}失败（{exc}），{seconds:.1f} 秒后重试……')
            time.sleep(seconds)
    raise AssertionError('unreachable')


def clean_name(name: Any, limit: int = 110) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', str(name or '').strip())
    text = re.sub(r'\s+', ' ', text).strip(' .')
    text = text[:limit].rstrip(' .') or '未命名'
    if text.split('.')[0].upper() in {
        'CON', 'PRN', 'AUX', 'NUL', 'COM1', 'COM2', 'COM3', 'COM4',
        'COM5', 'COM6', 'COM7', 'COM8', 'COM9', 'LPT1', 'LPT2',
        'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
    }:
        text = '_' + text
    return text


def json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def valid_existing_media(path: Path) -> bool:
    return (path.is_file() and path.stat().st_size > 0 and
            path.suffix.lower() in MEDIA_EXT and
            not path.name.lower().endswith(TEMP_SUFFIXES))


def normalize_id(value: str) -> str:
    value = value.strip()
    if BV_RE.fullmatch(value):
        return 'BV' + value[2:]
    if AV_RE.fullmatch(value):
        return 'av' + str(int(value[2:]))
    raise AppError(f'无效 AV/BV 号：{value}')


def extract_ids(text: str) -> list[str]:
    seen = set()
    ids = []
    for match in VIDEO_ID_RE.finditer(text):
        item = normalize_id(match.group())
        key = item.lower()
        if key not in seen:
            ids.append(item)
            seen.add(key)
    return ids


def _normalise_netscape_cookie_times(jar: http.cookiejar.MozillaCookieJar) -> None:
    """Netscape exports use expiry=0 for browser-session cookies.

    Python's CookieJar interprets that as 1970-01-01 (expired).  Merely
    passing ignore_expires=True to load is insufficient: add_cookie_header()
    still excludes those cookies.  Convert *only* expiry=0 to a session cookie;
    keep actual expiration dates in force.
    """
    for cookie in list(jar):
        if cookie.expires == 0:
            cookie.expires = None
            cookie.discard = True
        elif cookie.is_expired():
            jar.clear(cookie.domain, cookie.path, cookie.name)


def _cookie_names_sent_to_bili_api(jar: http.cookiejar.CookieJar) -> set[str]:
    """Inspect effective Cookie *names*, never print or log secret values."""
    request = urllib.request.Request('https://api.bilibili.com/x/web-interface/nav')
    jar.add_cookie_header(request)
    header = request.get_header('Cookie') or ''
    return {part.strip().partition('=')[0]
            for part in header.split(';') if '=' in part}


def get_cookie_jar() -> http.cookiejar.MozillaCookieJar:
    jar = http.cookiejar.MozillaCookieJar(str(COOKIE_FILE))
    if COOKIE_FILE.is_file():
        try:
            # Read session cookies before normalizing their zero expiry value.
            jar.load(ignore_discard=True, ignore_expires=True)
            _normalise_netscape_cookie_times(jar)
        except Exception as exc:
            raise AppError(f'已保存的 cookies.txt 无法读取：{exc}') from exc
    return jar


def session_set(source: str) -> None:
    path = Path(source).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_file():
        alt = ROOT / source
        if alt.is_file():
            path = alt
        else:
            raise AppError(f'找不到 Cookie 文件：{source}')
    jar = http.cookiejar.MozillaCookieJar(str(path))
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception as exc:
        raise AppError(f'不是有效的 Netscape cookies.txt：{exc}') from exc
    _normalise_netscape_cookie_times(jar)
    cookies = list(jar)
    if not cookies:
        raise AppError('Cookie 文件没有可使用的 Cookie（文件可能已过期）。')
    if not any('bilibili.com' in c.domain.lower() for c in cookies):
        raise AppError('Cookie 文件里没有 bilibili.com 域名的数据。')
    names = _cookie_names_sent_to_bili_api(jar)
    COOKIE_DIR.mkdir(exist_ok=True)
    # Keep a dedicated Netscape jar. Do not echo any authentication secrets.
    jar.save(str(COOKIE_FILE), ignore_discard=True, ignore_expires=True)
    try:
        COOKIE_FILE.chmod(0o600)
    except OSError:
        pass
    say(f'已导入 {len(cookies)} 条 Cookie。已保存在脚本旁的私有目录中。')
    if 'SESSDATA' not in names:
        say('【提醒】没有可发送给 B站 API 的 SESSDATA；评论接口可能返回 -101。'
            '请确认在已登录的 B站页面导出当前站点全部 Cookie。')
    else:
        say('登录凭证检查：SESSDATA 可以随 API 请求发送（尚未验证服务端登录状态）。')
    say('请勿公开或上传 .bilibili_session 文件夹。')


def session_status() -> None:
    if not COOKIE_FILE.is_file():
        say('当前没有导入 Cookie。可运行：session set cookies.txt')
        return
    jar = get_cookie_jar()
    cookies = list(jar)
    names = _cookie_names_sent_to_bili_api(jar)
    say(f'已导入 Cookie：{len(cookies)} 条；API 请求会携带 SESSDATA：'
        f'{"是" if "SESSDATA" in names else "否"}。')
    say('本地检测不代表服务器已确认登录；可运行 session verify 验证。')


def session_verify() -> None:
    """Verify login with Bilibili's own nav API; never disclose credentials."""
    jar = get_cookie_jar()
    if 'SESSDATA' not in _cookie_names_sent_to_bili_api(jar):
        raise AppError('未检测到可发送给 B站 API 的 SESSDATA。'
                       '请从已登录 B站的浏览器重新导出 Netscape Cookie。')
    try:
        data = BiliHttp().api('/x/web-interface/nav', {})
    except AppError as exc:
        if 'code=-101' in str(exc):
            raise AppError('B站未承认当前登录状态（-101）。'
                           '请确认 Cookie 属于已登录的小号，必要时重新导出。') from exc
        raise
    if not isinstance(data, dict) or not data.get('isLogin'):
        raise AppError('B站返回未登录状态。请重新导出已登录账号的 Cookie。')
    say('验证成功：B站 API 已确认当前 Cookie 处于登录状态。')


def _use_anonymous_download(reason: str) -> None:
    """Discard expired credentials for *this run*, not from disk."""
    global RUNTIME_ANONYMOUS
    if RUNTIME_ANONYMOUS:
        return
    RUNTIME_ANONYMOUS = True
    say(f'【登录状态已失效】{reason}')
    say('【自动切换】本次任务后续请求不再携带 Cookie；改用匿名模式下载公开视频。')
    say('  已保存的 Cookie 文件未删除；评论区、会员内容等需要登录的项目须重新导入有效 Cookie。')


def prepare_download_login() -> None:
    """Check once at task launch; distinguish expired login from network faults.

    A valid Cookie is kept. Only a missing SESSDATA or an explicit response
    declaring the login invalid switches video requests to anonymous mode.
    """
    if not COOKIE_FILE.is_file() or RUNTIME_ANONYMOUS:
        return
    try:
        names = _cookie_names_sent_to_bili_api(get_cookie_jar())
    except (AppError, OSError) as exc:
        _use_anonymous_download(f'本地 Cookie 无法使用：{exc}')
        return
    if 'SESSDATA' not in names:
        _use_anonymous_download('当前 Cookie 已没有有效的 SESSDATA 登录凭据。')
        return
    try:
        data = BiliHttp().api('/x/web-interface/nav', {})
    except RateLimited:
        raise
    except AppError as exc:
        if re.search(r'(?<!\d)(?:code\s*=\s*)-101(?!\d)', str(exc)):
            _use_anonymous_download('B站 API 返回 -101：账号未登录。')
        else:
            say(f'【登录验证未完成】{exc}；暂时保留 Cookie，不将网络故障误判为过期。')
        return
    if isinstance(data, dict) and data.get('isLogin') is False:
        _use_anonymous_download('B站账号接口确认当前登录状态已失效。')
    elif isinstance(data, dict) and data.get('isLogin') is True:
        say('登录状态检查：Cookie 有效，继续使用登录账号下载。')
    else:
        say('【登录验证未完成】B站账号接口没有返回明确登录状态；暂时保留 Cookie。')


def session_clear() -> None:
    if COOKIE_FILE.exists():
        COOKIE_FILE.unlink()
        say('已清除本地保存的 Cookie。')
    else:
        say('当前没有保存的 Cookie。')


class BiliHttp:
    def __init__(self) -> None:
        self._anonymous = RUNTIME_ANONYMOUS
        self.opener = self._new_opener()

    @staticmethod
    def _new_opener():
        # Even cookies other than SESSDATA must not accompany anonymous requests.
        jar = http.cookiejar.CookieJar() if RUNTIME_ANONYMOUS else get_cookie_jar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def get(self, url: str, *, referer: str | None = None) -> tuple[bytes, str]:
        if self._anonymous != RUNTIME_ANONYMOUS:
            self.opener = self._new_opener()
            self._anonymous = RUNTIME_ANONYMOUS
        def operation() -> tuple[bytes, str]:
            check_rate_limit()
            sleep_request()
            headers = dict(HEADERS)
            if referer:
                headers['Referer'] = referer
            request = urllib.request.Request(url, headers=headers)
            try:
                with self.opener.open(request, timeout=40) as response:
                    size = response.headers.get('Content-Length')
                    if size and int(size) > 60 * 1024 * 1024:
                        raise AppError('附加资源体积超过 60 MiB，未下载。')
                    payload = response.read(60 * 1024 * 1024 + 1)
                    if len(payload) > 60 * 1024 * 1024:
                        raise AppError('附加资源体积超过 60 MiB，未下载。')
                    return payload, response.headers.get('Content-Type', '')
            except urllib.error.HTTPError as exc:
                if exc.code in (412, 429):
                    trip_rate_limit(f'HTTP {exc.code}')
                    raise RateLimited(f'HTTP {exc.code}') from exc
                raise
        return run_retry(operation, '网络请求')

    def api(self, path: str, args: dict[str, Any]) -> Any:
        url = 'https://api.bilibili.com' + path + '?' + urllib.parse.urlencode(args)
        raw, _ = self.get(url)
        try:
            result = json.loads(raw)
        except Exception as exc:
            raise AppError(f'B站 API 未返回合法 JSON：{path}') from exc
        code = result.get('code')
        if code != 0:
            message = result.get('message') or result.get('msg') or '未知错误'
            if code == -101 and COOKIE_FILE.is_file() and not RUNTIME_ANONYMOUS:
                _use_anonymous_download('B站 API 返回 -101：登录凭据已失效。')
            if code in (-352, -401, -412, 429, 412):
                trip_rate_limit(f'B站 API code={code}：{message}')
                raise RateLimited(f'B站 API code={code}：{message}')
            raise AppError(f'B站 API code={code}：{message}')
        return result.get('data')

    def view(self, video_id: str) -> dict[str, Any]:
        args = {'bvid': video_id} if video_id.lower().startswith('bv') else {'aid': video_id[2:]}
        return run_retry(lambda: self.api('/x/web-interface/view', args), '获取视频资料')

    def tags(self, meta: dict[str, Any]) -> list[str]:
        args = {'bvid': meta['bvid']}
        data = run_retry(lambda: self.api('/x/tag/archive/tags', args), '获取视频标签')
        if not isinstance(data, list):
            raise AppError('标签 API 返回内容异常')
        return [item['tag_name'] for item in data if isinstance(item, dict) and item.get('tag_name')]

    def card(self, uid: str) -> dict[str, Any]:
        data = run_retry(lambda: self.api('/x/web-interface/card', {'mid': uid}), '获取 UP 主资料')
        card = data.get('card') if isinstance(data, dict) else None
        if not isinstance(card, dict) or not card.get('name'):
            raise AppError('用户卡片未返回昵称')
        count = (data.get('archive_count') if isinstance(data, dict) else None) or card.get('archive_count')
        try:
            count = int(count) if count is not None else None
        except (ValueError, TypeError):
            count = None
        return {
            'uid': str(uid),
            'name': card['name'],
            'signature': card.get('sign') or '',
            'avatar_url': card.get('face') or '',
            'video_count': count,
        }


def new_ydl(extra: dict[str, Any] | None = None):
    try:
        import yt_dlp
    except ImportError as exc:
        raise AppError('尚未安装 yt-dlp。请运行：py -m pip install -U yt-dlp') from exc

    class ThrottledYoutubeDL(yt_dlp.YoutubeDL):
        def urlopen(self, request):
            check_rate_limit()
            sleep_request()
            try:
                return super().urlopen(request)
            except Exception as exc:
                status = getattr(exc, 'status', getattr(exc, 'code', None))
                if status in (412, 429) or is_rate_limited(exc):
                    trip_rate_limit(f'HTTP {status}' if status in (412, 429) else exc)
                    check_rate_limit()
                raise

    class Logger:
        def debug(self, msg):
            pass
        def warning(self, msg):
            if is_rate_limited(str(msg)):
                trip_rate_limit(msg)
            say('  [yt-dlp 警告] ' + str(msg))
        def error(self, msg):
            if is_rate_limited(str(msg)):
                trip_rate_limit(msg)
            say('  [yt-dlp 错误] ' + str(msg))

    options: dict[str, Any] = {
        'quiet': True,
        'no_warnings': False,
        'logger': Logger(),
        'noplaylist': True,
        'cachedir': str(ROOT / '.bilibili_cache'),
        'http_headers': HEADERS,
        # Outer run_retry handles transient faults. Disable yt-dlp's nested retries
        # so risk-control responses cannot be retried internally.
        'retries': 0,
        'fragment_retries': 0,
        'extractor_retries': 0,
        'file_access_retries': 3,
        'skip_unavailable_fragments': False,
        'continuedl': True,
        'overwrites': False,
        'noprogress': False,
        'ignoreerrors': False,
        'merge_output_format': 'mp4/mkv',
        'concurrent_fragment_downloads': 1,
    }
    if COOKIE_FILE.is_file() and not RUNTIME_ANONYMOUS:
        options['cookiefile'] = str(COOKIE_FILE)
    if extra:
        options.update(extra)
    return ThrottledYoutubeDL(options)


def list_user_videos(uid: str) -> list[str]:
    url = f'https://space.bilibili.com/{uid}/video'

    def operation() -> list[str]:
        seen: set[str] = set()
        videos: list[str] = []
        with new_ydl({'extract_flat': True, 'noplaylist': False}) as ydl:
            def traverse(page_url: str, depth: int = 0) -> None:
                if depth > 3:
                    return
                info = ydl.extract_info(page_url, download=False, process=False)
                if not isinstance(info, dict) or info.get('_type') not in ('playlist', 'multi_video'):
                    video_id = str((info or {}).get('id') or page_url) if isinstance(info, dict) else page_url
                    ids = extract_ids(video_id + ' ' + page_url)
                    for video in ids:
                        if video.lower() not in seen:
                            seen.add(video.lower())
                            videos.append(video)
                    return
                for item in info.get('entries') or []:
                    if not isinstance(item, dict):
                        continue
                    address = str(item.get('url') or '')
                    ids = extract_ids(address + ' ' + str(item.get('id') or ''))
                    if ids:
                        for video in ids:
                            if video.lower() not in seen:
                                seen.add(video.lower())
                                videos.append(video)
                    elif address.startswith('https://') and depth < 3:
                        traverse(address, depth + 1)
            traverse(url)
        return videos
    return run_retry(operation, '获取 UP 主投稿列表')



@dataclass(frozen=True)
class PlaylistRef:
    """One Bilibili folder, UGC collection (season), or video series."""
    kind: str
    list_id: str
    mid: str | None = None

    @property
    def key(self) -> str:
        return f'{self.kind}-{self.mid + "-" if self.mid else ""}{self.list_id}'

    @property
    def canonical_url(self) -> str:
        if self.kind == 'favorite':
            return f'https://www.bilibili.com/medialist/detail/ml{self.list_id}'
        return (f'https://space.bilibili.com/{self.mid}/lists/{self.list_id}'
                f'?type={"series" if self.kind == "series" else "season"}')


def parse_playlist_ref(raw: str) -> PlaylistRef:
    """Normalize both old and new Bilibili list page URLs.

    Ambiguous URLs (lacking a list ID or an explicit type) are rejected so we
    never silently fall back to the entire uploader's uploads.
    """
    value = raw.strip().strip('"\'')
    if re.fullmatch(r'(?i)ml\d+', value):
        return PlaylistRef('favorite', str(int(value[2:])))
    if value.startswith('//'):
        value = 'https:' + value
    if not re.match(r'(?i)^https?://', value):
        value = 'https://' + value
    url = urllib.parse.urlsplit(value)
    host = (url.hostname or '').lower()
    if host not in {'bilibili.com', 'www.bilibili.com', 'space.bilibili.com'}:
        raise AppError('只支持 bilibili.com 的收藏夹 / 合集 / 视频列表链接。')
    path = url.path.rstrip('/')
    query = urllib.parse.parse_qs(url.query)
    def one(name: str) -> str:
        return (query.get(name) or [''])[0]
    def natural(value: str, label: str) -> str:
        if not value.isdecimal() or int(value) <= 0:
            raise AppError(f'{label} 必须是正整数。')
        return str(int(value))

    fav = re.fullmatch(r'/medialist/detail/ml(\d+)', path, flags=re.I)
    if fav:
        return PlaylistRef('favorite', natural(fav.group(1), '收藏夹ID'))
    old_fav = re.fullmatch(r'/(\d+)/favlist', path) if host == 'space.bilibili.com' else None
    if old_fav and one('fid'):
        return PlaylistRef('favorite', natural(one('fid'), '收藏夹ID'))
    uid_list = re.fullmatch(r'/(\d+)/lists/(\d+)', path) if host == 'space.bilibili.com' else None
    if uid_list:
        mid, sid = uid_list.groups()
        kind = one('type').lower()
        if kind not in {'season', 'series'}:
            # New-style /lists/ URLs sometimes omit type. Use API detection.
            kind = 'auto'
        return PlaylistRef(kind, natural(sid, '列表ID'), natural(mid, 'UID'))
    old_list = re.fullmatch(r'/(\d+)/channel/(seriesdetail|collectiondetail)', path) if host == 'space.bilibili.com' else None
    if old_list:
        mid, mode = old_list.groups()
        return PlaylistRef('series' if mode == 'seriesdetail' else 'season',
                           natural(one('sid'), '列表ID'), natural(mid, 'UID'))
    player_list = re.fullmatch(r'/list/(\d+)', path) if host in {'www.bilibili.com', 'bilibili.com'} else None
    if player_list:
        kind = one('type').lower()
        if kind not in {'season', 'series'}:
            kind = 'auto'
        return PlaylistRef(kind, natural(one('sid'), '列表ID'),
                           natural(player_list.group(1), 'UID'))
    raise AppError('无法识别列表链接。请复制收藏夹详情页，或 /lists/ID、/list/UID?sid=ID 的完整链接。')


def _playlist_page(http: BiliHttp, ref: PlaylistRef, page: int) -> dict[str, Any]:
    if ref.kind == 'favorite':
        result = http.api('/x/v3/fav/resource/list',
                          {'media_id': ref.list_id, 'pn': page, 'ps': 20,
                           'platform': 'web'})
    elif ref.kind == 'season':
        result = http.api('/x/polymer/web-space/seasons_archives_list',
                          {'mid': ref.mid, 'season_id': ref.list_id,
                           'page_num': page, 'page_size': 30})
    else:
        result = http.api('/x/series/archives',
                          {'mid': ref.mid, 'series_id': ref.list_id,
                           'pn': page, 'ps': 30})
    if not isinstance(result, dict):
        raise AppError(f'第 {page} 页没有返回有效的列表信息。')
    return result


def _video_token_in_list(entry: dict[str, Any], kind: str) -> str | None:
    if kind == 'favorite' and entry.get('type') not in (None, 2, '2'):
        return None  # audio / embedded playlists are not individual videos
    bvid = str(entry.get('bvid') or '')
    if BV_RE.fullmatch(bvid):
        return normalize_id(bvid)
    aid = entry.get('aid') or entry.get('id')
    if str(aid or '').isdecimal() and int(aid) > 0:
        return 'av' + str(int(aid))
    return None


def _read_playlist_kind(http: BiliHttp, ref: PlaylistRef) -> tuple[PlaylistRef, dict[str, Any]]:
    if ref.kind != 'auto':
        return ref, _playlist_page(http, ref, 1)
    failures: list[str] = []
    for kind in ('season', 'series'):
        variant = PlaylistRef(kind, ref.list_id, ref.mid)
        try:
            data = _playlist_page(http, variant, 1)
            if isinstance(data.get('archives'), list):
                return variant, data
            failures.append(f'{kind}: 列表响应未含视频数组')
        except RateLimited:
            raise
        except AppError as exc:
            failures.append(f'{kind}: {str(exc)[:110]}')
    raise AppError('未能识别此列表是合集还是视频列表，请使用带 type=season 或 type=series 的链接。'
                   + '；'.join(failures))


def list_playlist_videos(http: BiliHttp, ref: PlaylistRef) -> tuple[PlaylistRef, str, list[str], list[dict[str, Any]]]:
    """Enumerate a stable, ordered list with Bilibili's paginated endpoints."""
    ref, first = _read_playlist_kind(http, ref)
    ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    seen: set[str] = set()
    title = ''
    count = 0
    for page in range(1, 501):
        data = first if page == 1 else _playlist_page(http, ref, page)
        if ref.kind == 'favorite':
            info = data.get('info') or {}
            if isinstance(info, dict) and not title:
                title = str(info.get('title') or '')
            entries = data.get('medias') or []
            limit = 20
            has_more = data.get('has_more')
        else:
            meta = data.get('meta') or {}
            if isinstance(meta, dict) and not title:
                title = str(meta.get('name') or '')
            entries = data.get('archives') or []
            limit = 30
            has_more = None
        if not isinstance(entries, list):
            raise AppError(f'第 {page} 页的视频列表结构异常。')
        for entry in entries:
            count += 1
            if not isinstance(entry, dict):
                skipped.append({'page': page, 'reason': '条目格式异常'})
                continue
            token = _video_token_in_list(entry, ref.kind)
            if not token:
                skipped.append({'page': page, 'type': entry.get('type'),
                                'title': str(entry.get('title') or '')[:150],
                                'reason': '非视频条目或缺少 AV/BV ID'})
            elif token.lower() not in seen:
                seen.add(token.lower())
                ids.append(token)
        say(f'  列表第 {page} 页：读取 {len(entries)} 项，累计 {len(ids)} 个视频……')
        if ref.kind == 'favorite':
            if has_more is False:
                break
            if has_more is True:
                if not entries:
                    raise AppError('收藏夹接口声称还有下一页，但返回空列表，已停止以免漏项。')
                continue
        page_info = data.get('page') or {}
        total = page_info.get('total') if isinstance(page_info, dict) else None
        if total is not None and str(total).isdecimal() and int(total) <= page * limit:
            break
        if len(entries) < limit:
            break
        if not entries:
            break
    else:
        raise AppError('列表超过 500 页，已中止枚举，防止无界请求。')
    if ref.kind == 'series' and not title:
        try:
            meta_data = http.api('/x/series/series', {'series_id': ref.list_id})
            if isinstance(meta_data, dict):
                title = str((meta_data.get('meta') or {}).get('name') or '')
        except RateLimited:
            raise
        except AppError as exc:
            say(f'  读取视频列表标题失败，使用默认名称：{exc}')
    title = clean_name(title or {'favorite': '收藏夹', 'season': '合集', 'series': '视频列表'}[ref.kind])
    say(f'列表枚举完成：共 {count} 项、{len(ids)} 个不重复视频、{len(skipped)} 个无法作为视频下载的条目。')
    return ref, title, ids, skipped


def playlist_folder(ref: PlaylistRef, title: str) -> Path:
    LIST_DOWNLOAD.mkdir(parents=True, exist_ok=True)
    suffix = f'[{ref.key}]'
    for candidate in LIST_DOWNLOAD.iterdir():
        if candidate.is_dir() and candidate.name.endswith(suffix):
            return candidate
    folder = LIST_DOWNLOAD / f'{clean_name(title, 80)}{suffix}'
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_playlist_manifest(folder: Path, ref: PlaylistRef, title: str,
                           ids: list[str], skipped: list[dict[str, Any]]) -> None:
    json_atomic(folder / '列表清单.json', {
        'title': title, 'kind': ref.kind, 'id': ref.list_id,
        'uploader_id': ref.mid, 'url': ref.canonical_url,
        'updated_at': dt.datetime.now().astimezone().isoformat(),
        'video_count': len(ids), 'videos': [
            {'index': i, 'video_id': video} for i, video in enumerate(ids, 1)],
        'unlisted_items': skipped,
    })

def parse_parts(meta: dict[str, Any]) -> list[Part]:
    results = []
    for index, page in enumerate(meta.get('pages') or []):
        if not isinstance(page, dict):
            continue
        number = int(page.get('page') or index + 1)
        cid = int(page.get('cid') or 0)
        if cid:
            results.append(Part(number, str(page.get('part') or f'P{number}'), cid))
    if not results and meta.get('cid'):
        results = [Part(1, str(meta.get('title') or 'P1'), int(meta['cid']))]
    return results


def video_formats(info: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in info.get('formats') or []
            if isinstance(f, dict) and f.get('vcodec') != 'none'
            and f.get('url')]


def audio_formats(info: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in info.get('formats') or []
            if isinstance(f, dict) and f.get('acodec') not in (None, 'none')
            and f.get('vcodec') == 'none' and f.get('url')]


def qn(fmt: dict[str, Any]) -> int:
    try:
        return int(fmt.get('quality') or fmt.get('format_id') or 0)
    except (TypeError, ValueError):
        return 0


def visual_rank(fmt: dict[str, Any]) -> tuple[float, ...]:
    # Bilibili's quality code is the primary ordering; use bandwidth only within a tier.
    quality = qn(fmt)
    rank_map = {127: 13, 126: 12, 125: 11, 120: 10,
                116: 9, 112: 8, 80: 7, 74: 6.5, 64: 6, 48: 5.5,
                32: 4, 16: 3, 15: 2.9}
    height = float(fmt.get('height') or 0)
    rank = rank_map.get(quality, height / 300.0)
    return (rank, height, float(fmt.get('fps') or 0),
            float(fmt.get('tbr') or fmt.get('vbr') or 0),
            float(fmt.get('filesize') or 0))


def choose_video(info: dict[str, Any], quality: str | None) -> dict[str, Any] | None:
    options = video_formats(info)
    if not options:
        return None
    if quality == 'lowest':
        return min(options, key=lambda f: (visual_rank(f)[0],
                                         -(float(f.get('tbr') or 0))))
    if quality in (None, 'highest', 'highest-strict'):
        return max(options, key=visual_rank)
    if quality == '2k':
        # Bilibili has no stable 2K qn. Only accept a *real* 1440p stream.
        chosen = [f for f in options if int(f.get('height') or 0) == 1440
                  and qn(f) not in {120, 125, 126, 127}]
    else:
        chosen = [f for f in options if qn(f) in QUALITY_IDS.get(quality, set())]
    return max(chosen, key=visual_rank) if chosen else None


def choose_audio(info: dict[str, Any]) -> dict[str, Any] | None:
    options = audio_formats(info)
    return max(options, key=lambda f: (float(f.get('tbr') or 0),
                                      float(f.get('abr') or 0),
                                      float(f.get('filesize') or 0))) if options else None


def format_selector(video: dict[str, Any] | None, audio: dict[str, Any] | None,
                    kind: str) -> str | None:
    if kind == 'audio':
        return str(audio['format_id']) if audio else None
    if not video:
        return None
    vf = str(video['format_id'])
    if kind == 'video':
        # Old-style merged streams cannot be treated as true video-only.
        return vf if video.get('vcodec') is not None else None
    if video.get('vcodec') is None or video.get('acodec') not in (None, 'none'):
        return vf  # Pre-merged legacy stream; no independent audio needed.
    if audio:
        return vf + '+' + str(audio['format_id'])
    return None  # A "merged" output must actually include audio.



# These labels report the actually selected Bilibili format, not the
# requested --quality.  Do not infer high-bitrate/60fps tiers from height alone.
BILI_QUALITY_LABELS: dict[int, str] = {
    127: '8K 超高清', 126: '4K 杜比视界', 125: '4K HDR',
    120: '4K 超高清', 116: '1080P 60帧', 112: '1080P 高码率',
    80: '1080P 高清', 74: '720P 60帧', 64: '720P 高清',
    48: '720P 高清', 32: '480P 清晰', 16: '360P 流畅',
    15: '360P 流畅',
}


def selected_quality_label(video: dict[str, Any]) -> str:
    """Best available description of the chosen stream, never the request."""
    code = qn(video)
    if code in BILI_QUALITY_LABELS:
        return BILI_QUALITY_LABELS[code]
    note = str(video.get('format_note') or '').strip()
    if note and note.lower() not in {'none', 'unknown', 'video only'}:
        return note
    try:
        height = int(video.get('height') or 0)
    except (TypeError, ValueError, OverflowError):
        height = 0
    if height:
        return f'{height}P（未标明具体档位）'
    return '未知画质（来源未提供档位）'


def _display_codec(value: Any, *, audio: bool) -> str:
    original = str(value or '').strip()
    if not original or original.lower() in {'none', 'unknown', 'null'}:
        return '未提供'
    lower = original.lower()
    if audio:
        names = (
            ('mp4a', 'AAC'), ('aac', 'AAC'), ('opus', 'Opus'),
            ('flac', 'FLAC'), ('alac', 'ALAC'), ('vorbis', 'Vorbis'),
            ('eac3', 'E-AC-3'), ('ec-3', 'E-AC-3'), ('ac-3', 'AC-3'),
            ('mp3', 'MP3'),
        )
    else:
        names = (
            ('avc1', 'AVC/H.264'), ('avc3', 'AVC/H.264'),
            ('h264', 'AVC/H.264'), ('h.264', 'AVC/H.264'),
            ('hev1', 'HEVC/H.265'), ('hvc1', 'HEVC/H.265'),
            ('hevc', 'HEVC/H.265'), ('h265', 'HEVC/H.265'),
            ('av01', 'AV1'), ('av1', 'AV1'),
            ('vp09', 'VP9'), ('vp9', 'VP9'),
        )
    for prefix, friendly in names:
        if lower.startswith(prefix):
            return friendly if lower == prefix else f'{friendly}（{original}）'
    return original


def _display_fps(value: Any) -> str:
    try:
        if isinstance(value, str) and '/' in value:
            numerator, denominator = value.split('/', 1)
            fps = float(numerator) / float(denominator)
        else:
            fps = float(value)
        if 0 < fps < 1000:
            return f'{fps:.2f}'.rstrip('0').rstrip('.') + ' FPS'
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        pass
    return '未提供'


def _format_id_label(fmt: dict[str, Any] | None) -> str:
    value = str((fmt or {}).get('format_id') or '').strip()
    return value if value else '未知'


def log_selected_formats(video: dict[str, Any] | None,
                         audio: dict[str, Any] | None, kind: str) -> None:
    """Log exactly the streams that format_selector() will pass to yt-dlp.

    No extra network requests. Missing metadata is marked as unavailable
    instead of being guessed from the requested quality or format IDs.
    """
    if kind == 'audio':
        say('      实际选择：仅音频（无视频画质）')
        if audio:
            say(f'      音频编码：{_display_codec(audio.get("acodec"), audio=True)}'
                f' ｜ 音频流 ID：{_format_id_label(audio)}')
        else:
            say('      音频编码：未提供')
        return

    if not video:
        say('      实际选择：视频流不可用')
        return
    say(f'      实际画质：{selected_quality_label(video)}'
        f' ｜ 视频流 ID：{_format_id_label(video)}')
    width, height = video.get('width'), video.get('height')
    try:
        resolution = (f'{int(width)} × {int(height)}'
                      if int(width) > 0 and int(height) > 0 else '未提供')
    except (TypeError, ValueError, OverflowError):
        resolution = '未提供'
    say(f'      实际分辨率：{resolution} ｜ 帧率：{_display_fps(video.get("fps"))}')
    say(f'      视频编码：{_display_codec(video.get("vcodec"), audio=False)}')

    if kind == 'video':
        say('      音频编码：未选择（仅下载视频流）')
    elif video.get('acodec') not in (None, 'none', ''):
        # Some older Bilibili formats are pre-merged. format_selector()
        # chooses this single stream rather than the separate audio format.
        say(f'      音频编码：{_display_codec(video.get("acodec"), audio=True)}'
            '（视频流自带音频）')
    elif audio:
        say(f'      音频编码：{_display_codec(audio.get("acodec"), audio=True)}'
            f' ｜ 音频流 ID：{_format_id_label(audio)}')
    else:
        say('      音频编码：未提供')


def has_ffmpeg() -> bool:
    return shutil.which('ffmpeg') is not None and shutil.which('ffprobe') is not None


class Index:
    """A per-folder success ledger, verified against actual files on each lookup."""
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.path = folder / '.bilibili_download_index.json'
        try:
            doc = json.loads(self.path.read_text(encoding='utf-8'))
            self.done = doc.get('completed', {}) if isinstance(doc, dict) else {}
        except (OSError, ValueError):
            self.done = {}
        if not isinstance(self.done, dict):
            self.done = {}

    @staticmethod
    def key(bvid: str, part: int, quality: str | None, kind: str) -> str:
        return f'{bvid.lower()}|p{part}|{quality or "default"}|{kind}'

    def lookup(self, bvid: str, part: int, quality: str | None, kind: str) -> Path | None:
        name = self.done.get(self.key(bvid, part, quality, kind))
        if isinstance(name, str) and name == Path(name).name:
            file = self.folder / name
            if valid_existing_media(file):
                return file
        return None

    def record(self, bvid: str, part: int, quality: str | None, kind: str,
               path: Path) -> None:
        self.done[self.key(bvid, part, quality, kind)] = path.name
        json_atomic(self.path, {'version': 1, 'completed': self.done})

    def known_paths(self) -> set[str]:
        return {name for name in self.done.values() if isinstance(name, str)}


def find_old_media(folder: Path, meta: dict[str, Any], part: Part,
                   quality: str | None, kind: str, *, strict_kind: bool,
                   multipart: bool) -> Path | None:
    """Recognize previously saved ID-tagged media even if its title has changed."""
    bvid = str(meta['bvid']).lower()
    aid = str(meta.get('aid') or '')
    aliases = [f'[{bvid}]'] + ([f'[av{aid}]'] if aid else [])
    for path in folder.iterdir():
        if not valid_existing_media(path):
            continue
        lower = path.name.lower()
        matched = next((alias for alias in aliases if alias in lower), None)
        if matched is None:
            continue
        # Only inspect the suffix AFTER [BV/av] to avoid treating title words
        # such as "_audio" or "_1080p" as technical filename markers.
        trailing = lower.split(matched, 1)[1]
        if multipart and f'_{part.number}p：' not in trailing:
            continue
        if not multipart and re.search(r'_\d+p：', trailing):
            continue
        if quality is not None:
            if not re.search(r'_' + re.escape(quality.lower()) + r'(?=_|\.|$)', trailing):
                continue
        is_video = bool(re.search(r'_video(?=_\d+p：|\.|$)', trailing))
        is_audio = bool(re.search(r'_audio(?=_\d+p：|\.|$)', trailing))
        if strict_kind:
            if kind == 'video' and not is_video:
                continue
            if kind == 'audio' and not is_audio:
                continue
            if kind == 'merged' and (is_video or is_audio):
                continue
        return path
    return None


def file_stem(meta: dict[str, Any], shown_id: str, part: Part,
              quality: str | None, kind: str, *, easymode: bool,
              multipart: bool) -> str:
    stem = clean_name(meta.get('title'), 95)
    if not easymode:
        stem += f'[{shown_id}]'
        if quality is not None:
            stem += '_' + quality
        if kind in ('video', 'audio'):
            stem += '_' + kind
    if multipart:
        stem += f'_{part.number}P：{clean_name(part.title, 65)}'
    return stem


def has_stem_media(folder: Path, stem: str) -> Path | None:
    for path in folder.iterdir():
        if path.stem == stem and valid_existing_media(path):
            return path
    return None


def allocate_easymode_stem(folder: Path, stem: str, index: Index,
                           bvid: str, part: Part) -> str:
    # No ID is visible in easy mode. Avoid overwriting another same-title video.
    own = index.lookup(bvid, part.number, None, 'merged')
    if own:
        return own.stem
    candidate = stem
    n = 2
    while has_stem_media(folder, candidate):
        candidate = f'{stem} ({n})'
        n += 1
    return candidate


def only_media_for_stem(folder: Path, stem: str) -> Path | None:
    paths = [p for p in folder.iterdir() if p.stem == stem and valid_existing_media(p)]
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def download_selected(info: dict[str, Any], video: dict[str, Any] | None,
                      audio: dict[str, Any] | None, kind: str,
                      folder: Path, stem: str) -> Path:
    selector = format_selector(video, audio, kind)
    if not selector:
        raise AppError(f'{kind} 对应的媒体流不可用')
    if kind == 'merged' and '+' in selector and not has_ffmpeg():
        raise AppError('合并音视频需要 ffmpeg 和 ffprobe。请先安装，并确认它们在 PATH 中。')
    last_percent: dict[str, int] = {}
    def progress(event: dict[str, Any]) -> None:
        if event.get('status') == 'downloading':
            current = int(event.get('downloaded_bytes') or 0)
            total = int(event.get('total_bytes') or event.get('total_bytes_estimate') or 0)
            if not total:
                return
            percent = min(100, current * 100 // total)
            target = str(event.get('filename') or '')
            if percent >= last_percent.get(target, -10) + 10:
                last_percent[target] = percent
                say(f'      {kind} 下载进度：{percent}%')
        elif event.get('status') == 'finished':
            say(f'      {kind} 媒体流下载完成，正在整理/合并……')

    options = {
        'format': selector,
        'progress_hooks': [progress],
        # An absolute outtmpl already includes the destination directory.
        # Providing 'paths.home' too makes yt-dlp warn it is ignored.
        'outtmpl': {'default': str(folder / (stem + '.%(ext)s'))},
        'noplaylist': True,
        'overwrites': False,
    }

    def operation() -> Path:
        with new_ydl(options) as ydl:
            # Reuse extracted metadata; do not extract the same page 3 times for --type all.
            prepared = copy.deepcopy(info)
            ydl.process_ie_result(prepared, download=True)
        found = only_media_for_stem(folder, stem)
        if not found:
            raise AppError('下载器没有生成完整媒体文件（仅有临时文件不算成功）。')
        return found
    return run_retry(operation, f'下载 {kind}')


def download_asset(http: BiliHttp, url: str, dest_without_ext: Path,
                   *, known_ext: str | None = None) -> Path:
    raw, mime = http.get(url)
    if not raw:
        raise AppError('附加资源为空')
    url_ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    extension = known_ext or (url_ext if url_ext in {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
                              else '.png' if 'png' in mime else '.webp' if 'webp' in mime
                              else '.jpg')
    path = Path(str(dest_without_ext) + extension)
    if path.is_file() and path.stat().st_size > 0:
        return path
    tmp = path.with_name(path.name + '.part')
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def extra_stem(meta: dict[str, Any], shown_id: str, part: Part,
               easymode: bool, multipart: bool) -> str:
    result = clean_name(meta.get('title'), 95)
    if not easymode:
        result += f'[{shown_id}]'
    if multipart:
        result += f'_{part.number}P：{clean_name(part.title, 65)}'
    return result


def existing_extra(folder: Path, meta: dict[str, Any], part: Part,
                   kind: str, multipart: bool) -> Path | None:
    """Find an existing asset by stable video ID, even after title changes."""
    bvid = str(meta['bvid']).lower()
    aid = str(meta.get('aid') or '')
    aliases = [f'[{bvid}]'] + ([f'[av{aid}]'] if aid else [])
    for path in folder.iterdir():
        if not path.is_file() or path.stat().st_size == 0:
            continue
        lower = path.name.lower()
        if not any(alias in lower for alias in aliases):
            continue
        if kind == 'info' and not lower.endswith('_info.json'):
            continue
        if kind == 'bulletcomm' and not lower.endswith('_bulletcomm.xml'):
            continue
        if kind == 'cover' and not (path.stem.lower().endswith('_cover')
                                   and path.suffix.lower() in {'.jpg', '.png', '.jpeg', '.webp', '.gif'}):
            continue
        if kind != 'cover' and multipart and f'_{part.number}p：' not in lower:
            continue
        if kind != 'cover' and not multipart and re.search(r'_\d+p：', lower):
            continue
        return path
    return None


# Bilibili's legacy/current XML danmaku endpoints may return raw DEFLATE
# even when the request did not advertise Accept-Encoding. Parse only after
# decompressing, and never save compressed, HTML, or API-error data as .xml.
MAX_DANMAKU_XML = 60 * 1024 * 1024


def _inflate_danmaku(raw: bytes, wbits: int) -> bytes:
    """Decode a bounded compressed body; refuse truncated or oversized streams."""
    decompressor = zlib.decompressobj(wbits)
    data = decompressor.decompress(raw, MAX_DANMAKU_XML + 1)
    if len(data) > MAX_DANMAKU_XML:
        raise AppError('解压后的弹幕超过 60 MiB，已拒绝保存。')
    if not decompressor.eof:
        raise zlib.error('数据不完整或压缩格式不正确')
    return data


def parse_danmaku_xml(raw: bytes, mime: str = '') -> bytes:
    """Return checked, decompressed XML bytes suitable for saving verbatim."""
    if not raw:
        raise AppError('弹幕接口返回空内容。')

    data = raw
    # Prefer known magic numbers; otherwise try headerless DEFLATE. A valid
    # plain XML response is left completely unchanged, including its encoding.
    probe = raw.lstrip(b'\xef\xbb\xbf\x20\t\r\n')
    if not probe.startswith(b'<'):
        if raw.startswith(b'\x1f\x8b'):
            formats = [(zlib.MAX_WBITS | 16, 'gzip')]
        elif raw.startswith(b'\x78'):
            formats = [(zlib.MAX_WBITS, 'zlib'), (-zlib.MAX_WBITS, 'DEFLATE')]
        else:
            formats = [(-zlib.MAX_WBITS, 'DEFLATE'), (zlib.MAX_WBITS, 'zlib')]
        for wbits, _name in formats:
            try:
                data = _inflate_danmaku(raw, wbits)
                break
            except zlib.error:
                continue

    stripped = data.lstrip(b'\xef\xbb\xbf\x20\t\r\n')
    # Some HTTP 200 responses carry a JSON error or an HTML safety challenge.
    # Treat explicit risk signals as fatal so batch tasks preserve their cursor.
    if stripped.startswith(b'{'):
        try:
            body = json.loads(data)
        except (ValueError, UnicodeError):
            body = None
        if isinstance(body, dict):
            code = body.get('code')
            message = str(body.get('message') or body.get('msg') or '')[:160]
            if str(code) in {'-352', '-412', '-401', '412', '429'} or is_rate_limited(message):
                trip_rate_limit(f'弹幕接口返回风控/权限错误 code={code}: {message}')
                check_rate_limit()
            raise AppError(f'弹幕接口返回 JSON 错误 code={code}: {message}')

    preview = data[:2048].decode('utf-8', errors='replace').lower()
    if (stripped[:50].lower().startswith((b'<html', b'<!doctype html')) or
            b'<script' in stripped[:200].lower()):
        if (is_rate_limited(preview) or any(word in preview for word in
                ('captcha', 'challenge', 'access denied', '验证码', '安全验证', '访问异常', '异常请求'))):
            trip_rate_limit('弹幕接口返回了网页验证/访问限制，而不是 XML')
            check_rate_limit()
        raise AppError('弹幕接口返回 HTML 网页，而不是弹幕 XML；未保存该响应。')

    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise AppError(
            f'弹幕解压后仍不是合法 XML（Content-Type: {mime or "未知"}；'
            f'开头字节：{data[:12].hex()}）：{exc}'
        ) from exc
    if root.tag != 'i':
        raise AppError(f'弹幕接口返回的 XML 根标签为 {root.tag!r}，不是预期的 i，未保存。')
    return data


def write_extras(http: BiliHttp, folder: Path, meta: dict[str, Any],
                 part: Part, shown_id: str, include: set[str],
                 tags: list[str] | None, easymode: bool, multipart: bool,
                 is_first_part: bool) -> tuple[int, int]:
    base = extra_stem(meta, shown_id, part, easymode, multipart)
    created = failed = 0
    if 'bulletcomm' in include:
        path = folder / (base + '_bulletcomm.xml')
        if (not path.is_file() or path.stat().st_size == 0) and not existing_extra(
                folder, meta, part, 'bulletcomm', multipart):
            try:
                raw, mime = http.get(f'https://comment.bilibili.com/{part.cid}.xml')
                xml_bytes = parse_danmaku_xml(raw, mime)
                tmp = path.with_name(path.name + '.part')
                try:
                    tmp.write_bytes(xml_bytes)
                    os.replace(tmp, path)
                finally:
                    if tmp.exists():
                        tmp.unlink()
                created += 1
                say(f'  已保存弹幕：{path.name}')
            except RateLimited:
                raise
            except Exception as exc:
                failed += 1
                say(f'  弹幕保存失败：{exc}')
    if 'info' in include:
        path = folder / (base + '_info.json')
        if (not path.is_file() or path.stat().st_size == 0) and not existing_extra(
                folder, meta, part, 'info', multipart):
            try:
                if tags is None:
                    raise AppError('无法获取标签；本次不生成不完整的 info JSON')
                published = meta.get('pubdate')
                payload = {
                    'bvid': meta.get('bvid'), 'aid': meta.get('aid'),
                    'title': meta.get('title'), 'page': part.number,
                    'page_title': part.title, 'cid': part.cid,
                    'publish_timestamp': published,
                    'publish_time': dt.datetime.fromtimestamp(int(published),
                        dt.timezone(dt.timedelta(hours=8))).isoformat() if published else None,
                    'description': meta.get('desc') or '',
                    'tags': tags,
                    'uploader': meta.get('owner') or {},
                    'video_url': f'https://www.bilibili.com/video/{meta["bvid"]}?p={part.number}',
                }
                json_atomic(path, payload)
                created += 1
                say(f'  已保存资料：{path.name}')
            except RateLimited:
                raise
            except Exception as exc:
                failed += 1
                say(f'  资料保存失败：{exc}')
    # The cover is shared between all P of one BV. Save it once under the video base.
    if 'cover' in include and is_first_part:
        cover_base = clean_name(meta.get('title'), 95)
        if not easymode:
            cover_base += f'[{shown_id}]'
        prefix = cover_base + '_cover'
        already = [p for p in folder.iterdir() if p.stem == prefix
                   and p.is_file() and p.stat().st_size > 0
                   and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp', '.gif'}]
        if not already and not existing_extra(folder, meta, part, 'cover', multipart):
            try:
                thumb = str(meta.get('pic') or '').replace('http://', 'https://', 1)
                if not thumb:
                    raise AppError('视频没有提供封面 URL')
                result = download_asset(http, thumb, folder / prefix)
                created += 1
                say(f'  已保存封面：{result.name}')
            except RateLimited:
                raise
            except Exception as exc:
                failed += 1
                say(f'  封面保存失败：{exc}')
    return created, failed


def latest_snapshot(folder: Path) -> dict[str, Any] | None:
    for path in sorted(folder.glob('user-*.json'), reverse=True):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and 'uid' in data:
                return data
        except (OSError, ValueError):
            pass
    return None


def user_folder(uid: str, name: str) -> Path:
    ACCOUNT_DOWNLOAD.mkdir(parents=True, exist_ok=True)
    desired = ACCOUNT_DOWNLOAD / f'{clean_name(name, 70)}[{uid}]'
    existing = [p for p in ACCOUNT_DOWNLOAD.iterdir()
                if p.is_dir() and p.name.endswith(f'[{uid}]')]
    if desired in existing:
        return desired
    if len(existing) == 1 and not desired.exists():
        try:
            existing[0].rename(desired)
            say(f'  UP 主更名，已将文件夹同步改名：{desired.name}')
            return desired
        except OSError as exc:
            say(f'  文件夹无法改名（{exc}），继续使用旧文件夹。')
            return existing[0]
    desired.mkdir(exist_ok=True)
    return desired


def save_user_snapshot(http: BiliHttp, folder: Path, card: dict[str, Any]) -> None:
    previous = latest_snapshot(folder)
    fields = ('uid', 'name', 'signature', 'avatar_url', 'video_count')
    if previous and all(previous.get(field) == card.get(field) for field in fields):
        avatar = previous.get('avatar_file')
        if not avatar or (folder / str(avatar)).is_file():
            say('  UP 主资料未变化，不生成重复快照。')
            return
    timestamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    avatar_file: str | None = None
    if card.get('avatar_url'):
        link = str(card['avatar_url']).replace('http://', 'https://', 1)
        avatar_path = download_asset(http, link, folder / f'avatar-{timestamp}')
        avatar_file = avatar_path.name
    record = {**card, 'avatar_file': avatar_file, 'captured_at': dt.datetime.now().astimezone().isoformat()}
    json_atomic(folder / f'user-{timestamp}.json', record)
    say('  已保存新的用户资料快照' + ('及头像。' if avatar_file else '（用户无头像链接）。'))


def select_parts(parts: list[Part], requested: set[int] | None) -> list[Part]:
    if requested is None:
        return parts
    available = {part.number for part in parts}
    for number in sorted(requested - available):
        say(f'  提醒：P{number} 不存在，跳过。')
    return [part for part in parts if part.number in requested]


def parse_requested_parts(spec: str | None) -> set[int] | None:
    if spec is None:
        return None
    if not re.fullmatch(r'[0-9]+(?:\s*,\s*[0-9]+)*', spec.strip()):
        raise AppError('--P 格式应为正整数，以逗号分隔，例如：--P 1,3,5')
    result = {int(x.strip()) for x in spec.split(',')}
    if not result or min(result) < 1:
        raise AppError('--P 只能填写大于等于 1 的整数。')
    return result


def get_quality_levels(args: argparse.Namespace) -> list[str | None]:
    if args.easymode:
        return [None]
    if args.quality == 'all':
        return QUALITY_ALL
    return [args.quality]


def get_kinds(args: argparse.Namespace) -> list[str]:
    if args.easymode:
        return ['merged']
    return ['merged', 'video', 'audio'] if args.type == 'all' else [args.type]


def get_includes(args: argparse.Namespace) -> set[str]:
    if args.easymode:
        return set()
    if 'all' in (args.include or []):
        return {'bulletcomm', 'info', 'cover', 'comments'}
    return set(args.include or [])


def check_highest_strict(info: dict[str, Any], meta: dict[str, Any],
                         part: Part, selected: dict[str, Any]) -> bool:
    """Compare accessible qualities with advertised playurl support_formats.

    The API method is provided by yt-dlp's Bilibili extractor; if it changes,
    fail closed instead of claiming permission to the best native tier.
    """
    try:
        def operation():
            with new_ydl() as ydl:
                ie = ydl.get_info_extractor('BiliBili')
                return ie._download_playinfo(str(meta['bvid']), part.cid,
                                             query={'try_look': 1})
        play = run_retry(operation, '核验最高画质权限')
        advertised = {int(f['quality']) for f in play.get('support_formats') or []
                      if isinstance(f, dict) and str(f.get('quality') or '').isdigit()}
        if not advertised:
            say('  无法确认网站声明的最高画质；highest-strict 拒绝降级下载。')
            return False
        accessible = {qn(f) for f in video_formats(info)}
        rank = lambda value: visual_rank({'quality': value})[0]
        wanted = max(advertised, key=rank)
        actual = qn(selected)
        if rank(actual) < rank(wanted) or wanted not in accessible:
            say(f'  highest-strict：网站声明最高档 {wanted}，当前可访问档 {actual}；跳过，未降级。')
            return False
        return True
    except RateLimited:
        raise
    except Exception as exc:
        say(f'  highest-strict 无法可靠核验最高档权限：{exc}；本次跳过。')
        return False


def task_options(args: argparse.Namespace) -> dict[str, Any]:
    return {key: getattr(args, key, None) for key in
            ('type', 'quality', 'include', 'easymode', 'hardmode', 'parts')}


def task_identity(command: str, target: str, args: argparse.Namespace) -> str:
    material = json.dumps([command, target, task_options(args)],
                          sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(material.encode('utf-8')).hexdigest()[:20]


class TaskState:
    """Atomic, persistent task cursor; never stores cookies or network headers."""
    def __init__(self, doc: dict[str, Any], *, resumed: bool = False) -> None:
        self.doc = doc
        self.resumed = resumed
        self.path = TASK_DIR / (str(doc['id']) + '.json')

    @classmethod
    def existing(cls, command: str, target: str,
                 args: argparse.Namespace) -> 'TaskState | None':
        path = TASK_DIR / (task_identity(command, target, args) + '.json')
        if not path.is_file():
            return None
        task = cls.load(path)
        if task and task.unfinished:
            task.resumed = True
            return task
        return None

    @classmethod
    def create(cls, command: str, target: str, args: argparse.Namespace,
               ids: list[str], folder: Path, label: str) -> 'TaskState':
        resolved = folder.resolve()
        try:
            relative = str(resolved.relative_to(ROOT.resolve()))
        except ValueError as exc:
            raise AppError('任务保存目录必须在程序目录内。') from exc
        now = dt.datetime.now().astimezone().isoformat()
        task = cls({
            'version': 3,
            'id': task_identity(command, target, args),
            'command': command, 'target': target, 'label': label,
            'options': task_options(args),
            'ids': list(ids), 'folder': relative,
            'cursor': 0, 'status': 'ready',
            'position': None, 'reason': None,
            'created_at': now, 'updated_at': now,
        })
        task.save()
        return task

    @classmethod
    def load(cls, path: Path) -> 'TaskState | None':
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
            if (doc.get('version') != 3 or not isinstance(doc.get('ids'), list)
                    or not isinstance(doc.get('options'), dict)
                    or not isinstance(doc.get('cursor'), int)
                    or not 0 <= doc['cursor'] <= len(doc['ids'])
                    or not re.fullmatch(r'[0-9a-f]{20}', doc.get('id', ''))
                    or path.name != doc['id'] + '.json'
                    or doc.get('command') not in {'download', 'download-txt', 'download-user', 'download-list'}):
                return None
            rel = Path(doc.get('folder') or '')
            if rel.is_absolute() or not str((ROOT / rel).resolve()).startswith(str(ROOT.resolve()) + os.sep):
                return None
            return cls(doc)
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    @classmethod
    def latest(cls, identity: str | None = None) -> 'TaskState':
        if identity is not None and identity != 'latest':
            if not re.fullmatch(r'[0-9a-f]{20}', identity):
                raise AppError('任务编号格式不正确。')
            task = cls.load(TASK_DIR / (identity + '.json'))
            if task is None or not task.unfinished:
                raise AppError('找不到这个编号对应的未完成任务。')
            task.resumed = True
            return task
        candidates = sorted(TASK_DIR.glob('*.json'), key=lambda p: p.stat().st_mtime,
                            reverse=True) if TASK_DIR.exists() else []
        for path in candidates:
            task = cls.load(path)
            if task and task.unfinished:
                task.resumed = True
                return task
        raise AppError('没有找到未完成的任务。请先开始一个下载任务。')

    @property
    def unfinished(self) -> bool:
        return (self.doc.get('status') != 'completed'
                and int(self.doc['cursor']) < len(self.doc['ids']))

    @property
    def folder(self) -> Path:
        return ROOT / self.doc['folder']

    def args(self) -> argparse.Namespace:
        args = argparse.Namespace(command=self.doc['command'], **self.doc['options'])
        prepare_options(args)
        return args

    def save(self) -> None:
        self.doc['updated_at'] = dt.datetime.now().astimezone().isoformat()
        json_atomic(self.path, self.doc)

    def start_video(self, index: int) -> None:
        self.doc['cursor'] = index
        self.doc['status'] = 'running'
        self.doc['reason'] = None
        self.doc['position'] = {
            'video_index': index + 1, 'video_total': len(self.doc['ids']),
            'video_id': self.doc['ids'][index], 'stage': '获取视频资料',
            'part': None, 'quality': None, 'kind': None,
        }
        self.save()

    def stage(self, stage: str, *, part: int | None = None,
              quality: str | None = None, kind: str | None = None) -> None:
        position = self.doc.get('position')
        if isinstance(position, dict):
            position.update({'stage': stage, 'part': part,
                             'quality': quality, 'kind': kind})
            self.save()

    def advance(self, index: int) -> None:
        self.doc['cursor'] = index
        self.doc['position'] = None
        self.save()

    def stop(self, status: str, reason: str | None = None) -> None:
        self.doc['status'] = status
        self.doc['reason'] = reason
        self.save()


def execute_task(task: TaskState) -> int:
    """Resume at the interrupted video; Index fills its missing artifacts."""
    args = task.args()
    folder = task.folder
    folder.mkdir(parents=True, exist_ok=True)
    index = Index(folder)
    runner = Runner(args)
    ids: list[str] = task.doc['ids']
    start_at = task.doc['cursor']
    if task.resumed:
        say(f'恢复任务：{task.doc.get("label") or task.doc["target"]}')
        say(f'从第 {start_at + 1}/{len(ids)} 条继续：{ids[start_at]}')
        say('中断位置的视频会逐项检查并补齐缺失媒体；已完成文件不会重新下载。')
    else:
        say(f'任务进度保存在：{task.path}')
    try:
        for n in range(start_at, len(ids)):
            token = ids[n]
            task.start_video(n)
            if n > start_at or (task.resumed and n > 0):
                sleep_between()
            before_errors = runner.count_fails
            try:
                runner.run_video(token, folder, index,
                                 account_mode=(args.command == 'download-user'
                                               or args.command == 'download-list'
                                               or (task.resumed and n == start_at)),
                                 item_no=n + 1, checkpoint=task)
            except RateLimited:
                raise
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                runner.count_fails += 1
                say(f'  此视频失败：{exc}')
            if runner.count_fails > before_errors:
                say('  本条存在普通失败项，其他视频仍将继续；下次可重新运行补缺。')
            task.advance(n + 1)
        task.stop('completed')
        runner.summary()
        say('任务已结束，进度文件保留作记录。')
        return 1 if runner.count_fails else 0
    except RateLimited as exc:
        task.stop('blocked', str(exc))
        runner.summary()
        p = task.doc['position'] or {}
        say('\n【安全终止】检测到 B站限流/风控信号，整批任务已立即终止，不再重试或下载下一条。')
        say(f'已保存位置：第 {p.get("video_index", "?")}/{len(ids)} 条 '
            f'{p.get("video_id", "?")}；P{p.get("part") or "?"}；'
            f'{p.get("quality") or "默认画质"}；{p.get("kind") or p.get("stage") or "处理中"}')
        say('稍后可点图形界面的「恢复未完成任务」，或运行：py bilibili_downloader.py resume')
        say(f'触发原因：{str(exc)[:280]}')
        return 3
    except KeyboardInterrupt:
        task.stop('interrupted', '用户主动中止')
        say('\n已中止。进度保留；可使用「恢复未完成任务」。')
        return 130
    except Exception as exc:
        task.stop('interrupted', f'{type(exc).__name__}: {exc}')
        say(f'任务异常中断：{type(exc).__name__}: {exc}')
        return 1


# ------------------ 视频评论 JSON 归档（无需 HTML 或头像文件） ------------------
# 一级评论使用 WBI 游标；楼中楼使用页码。每页追加 JSONL，进度原子保存。
# 取得完整评论后才替换正式 JSON，保留旧数据并根据 rpid 增量合并。

WBI_MIXIN_INDEX = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44,
    52)


def comment_rpid(reply: dict[str, Any]) -> str:
    return str(reply.get('rpid_str') or reply.get('rpid') or '').strip()


def _comment_strid(value: Any) -> str:
    if value in (None, ''):
        return '0'
    return str(value)


CHINA_TZ = dt.timezone(dt.timedelta(hours=8))


def _china_time(timestamp: Any) -> str | None:
    """将接口时间转换为北京时间字符串；避免同一时间存储两份。"""
    try:
        return dt.datetime.fromtimestamp(int(timestamp), CHINA_TZ).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _asset_url(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return ''
    if value.startswith('//'):
        return 'https:' + value
    return value


def _comment_video_links(content: dict[str, Any]) -> list[dict[str, str]]:
    """只保存正文内真正的视频链接；保留原文占位词和网站给出的标题。"""
    jump = content.get('jump_url')
    if not isinstance(jump, dict):
        return []
    links: list[dict[str, str]] = []
    for placeholder, info in jump.items():
        if not isinstance(info, dict):
            continue
        values = [str(placeholder)]
        for key in ('appUrlSchema', 'jump_url', 'url', 'link', 'pc_url'):
            val = info.get(key)
            if isinstance(val, str):
                values.append(val)
        descriptor = ' '.join(values)
        # 其他视频分享会出现 BV、av、bilibili://video/... 等标识。
        video_id_match = VIDEO_ID_RE.search(descriptor)
        video_id = video_id_match.group(0) if video_id_match else ''
        if not video_id:
            aid_match = re.search(r'(?:bilibili://video/|/video/)(\d{1,20})(?!\d)', descriptor, re.I)
            if aid_match:
                video_id = 'av' + aid_match.group(1)
        if not video_id and not re.search(r'(?:bilibili://video/|bilibili\.com/video/)', descriptor, re.I):
            continue  # 跳转到专栏、商店、活动、笔记等不属于视频链接。
        result = {
            'text': str(placeholder),
            'title': str(info.get('title') or placeholder),
        }
        if video_id:
            if video_id[:2].lower() == 'bv':
                video_id = 'BV' + video_id[2:]
            else:
                video_id = 'av' + video_id[2:]
            result['video_id'] = video_id
            result['url'] = f'https://www.bilibili.com/video/{video_id}'
        else:
            original_url = next((u for u in values[1:] if u.startswith(('http://','https://'))), '')
            if original_url:
                result['url'] = original_url
        links.append(result)
    return links


def normalize_comment(raw: dict[str, Any], *, kind: str) -> dict[str, Any]:
    member = raw.get('member') if isinstance(raw.get('member'), dict) else {}
    content = raw.get('content') if isinstance(raw.get('content'), dict) else {}
    levels = member.get('level_info') if isinstance(member.get('level_info'), dict) else {}
    location = raw.get('reply_control') if isinstance(raw.get('reply_control'), dict) else {}
    raw_level = levels.get('current_level')
    try:
        level = int(raw_level) if raw_level is not None else None
    except (ValueError, TypeError):
        level = None
    pics = content.get('pictures') if isinstance(content.get('pictures'), list) else []
    images = list(dict.fromkeys(u for picture in pics if isinstance(picture, dict)
                               if (u := _asset_url(picture.get('img_src') or picture.get('url') or picture.get('src')))))
    emotes = content.get('emote') if isinstance(content.get('emote'), dict) else {}
    emote_urls = {str(label): u for label, item in emotes.items()
                  if isinstance(item, dict) if (u := _asset_url(item.get('url')))}
    people = content.get('members') if isinstance(content.get('members'), list) else []
    mentions = []
    for item in people:
        if not isinstance(item, dict):
            continue
        mid = item.get('mid') or item.get('uid')
        name = item.get('uname') or item.get('name')
        if mid not in (None, '') and name:
            data = {'uid': str(mid), 'name': str(name)}
            if data not in mentions:
                mentions.append(data)
    ip = location.get('location')
    if isinstance(ip, str):
        ip = ip.removeprefix('IP属地：').strip() or None
    else:
        ip = None
    return {
        'rpid': comment_rpid(raw),
        'type': kind,
        'root': _comment_strid(raw.get('root_str') or raw.get('root')),
        'parent': _comment_strid(raw.get('parent_str') or raw.get('parent')),
        'uid': _comment_strid(raw.get('mid_str') or raw.get('mid') or member.get('mid')),
        'name': member.get('uname') or '',
        'avatar': _asset_url(member.get('avatar')),
        'level': level,
        'time': _china_time(raw.get('ctime')),
        'ip': ip,
        'body': content.get('message') or '',
        'mentions': mentions,
        'emotes': emote_urls,
        'images': images,
        'links': _comment_video_links(content),
        'note_cvids': _comment_note_cvids(raw),
        'likes': int(raw.get('like') or 0),
    }

def _comment_paths(folder: Path, meta: dict[str, Any]) -> tuple[Path, Path, Path]:
    bvid = str(meta['bvid'])
    tail = '_comments.json'
    prior = next((p for p in folder.iterdir() if p.is_file() and
                  p.name.lower().endswith(f'[{bvid.lower()}]{tail}'.lower())), None)
    dest = prior or folder / (clean_name(meta.get('title'), 95) + f'[{bvid}]' + tail)
    progress_dir = folder / '.bilibili_comment_progress'
    prefix = f'{bvid}_comments'
    return (dest, progress_dir / (prefix + '.state.json'),
            progress_dir / (prefix + '.pages.jsonl'))


def _append_comment_page(path: Path, phase: str, rows: list[dict[str, Any]],
                         *, pinned_ids: set[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {'phase': phase, 'pinned': sorted(pinned_ids or []), 'replies': rows}
    with path.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n')
        handle.flush()
        os.fsync(handle.fileno())


def _read_comment_pages(path: Path, expected: int) -> list[dict[str, Any]]:
    if expected == 0:
        return []
    if not path.is_file():
        raise AppError('评论进度记录缺少分页数据；为避免遗漏，请手动备份并删除评论进度文件后重试。')
    records: list[dict[str, Any]] = []
    with path.open('r', encoding='utf-8') as file:
        for i in range(expected):
            line = file.readline()
            try:
                row = json.loads(line)
                if not isinstance(row.get('replies'), list) or row.get('phase') not in ('main', 'nested'):
                    raise ValueError('invalid page')
                records.append(row)
            except (ValueError, TypeError) as exc:
                raise AppError(f'评论进度文件第 {i+1} 页缺失或损坏；保留原文件，未继续抓取。') from exc
    return records


def _comment_wbi_key(http: BiliHttp) -> str:
    nav = http.api('/x/web-interface/nav', {})
    img = nav.get('wbi_img') if isinstance(nav, dict) else None
    if not isinstance(img, dict):
        raise AppError('导航接口没有提供 WBI 签名所需数据。')
    keys = ''.join(Path(urllib.parse.urlparse(str(img.get(k) or '')).path).stem
                   for k in ('img_url', 'sub_url'))
    if len(keys) < 64:
        raise AppError('B站 WBI 签名密钥格式不正确。')
    return ''.join(keys[i] for i in WBI_MIXIN_INDEX)[:32]


def _comment_main_page(http: BiliHttp, oid: str, offset: str,
                       signer: dict[str, Any]) -> dict[str, Any]:
    # WBI 签名必须以最终参数为准，签名后不再修改这些参数。
    if not signer.get('key') or time.time() - signer.get('time', 0) > 3600:
        signer['key'] = _comment_wbi_key(http)
        signer['time'] = time.time()
    params: dict[str, Any] = {
        'oid': oid, 'type': 1, 'mode': 2,
        'pagination_str': json.dumps({'offset': offset}, ensure_ascii=False, separators=(',', ':')),
        'web_location': 1315875,
    }
    params['wts'] = int(time.time())
    # B站 WBI 对 !'()* 等字符会先过滤再计算 MD5。
    clean = {key: re.sub(r"[!'()*]", '', str(value)) for key, value in params.items()}
    query = urllib.parse.urlencode(sorted(clean.items()))
    params['w_rid'] = hashlib.md5((query + signer['key']).encode('utf-8')).hexdigest()
    try:
        data = http.api('/x/v2/reply/wbi/main', params)
    except AppError as exc:
        # -403 也可能是过期签名；仅重取密钥后重试一次。
        if 'code=-403' not in str(exc):
            raise
        signer.clear()
        return _comment_main_page_refresh(http, oid, offset, signer)
    if not isinstance(data, dict) or not isinstance(data.get('cursor'), dict):
        raise AppError('评论主列表返回结构异常（缺少 cursor），不把它当成已抓全。')
    return data


def _comment_main_page_refresh(http: BiliHttp, oid: str, offset: str,
                               signer: dict[str, Any]) -> dict[str, Any]:
    signer['key'] = _comment_wbi_key(http)
    signer['time'] = time.time()
    params: dict[str, Any] = {
        'oid': oid, 'type': 1, 'mode': 2,
        'pagination_str': json.dumps({'offset': offset}, ensure_ascii=False, separators=(',', ':')),
        'web_location': 1315875, 'wts': int(time.time()),
    }
    clean = {key: re.sub(r"[!'()*]", '', str(value)) for key, value in params.items()}
    params['w_rid'] = hashlib.md5(
        (urllib.parse.urlencode(sorted(clean.items())) + signer['key']).encode()).hexdigest()
    result = http.api('/x/v2/reply/wbi/main', params)
    if not isinstance(result, dict) or not isinstance(result.get('cursor'), dict):
        raise AppError('评论主列表返回结构异常（重试签名后仍缺少 cursor）。')
    return result


def _comment_child_page(http: BiliHttp, oid: str, root: str, pn: int) -> dict[str, Any]:
    data = http.api('/x/v2/reply/reply', {'type': 1, 'oid': oid, 'root': root,
                                          'pn': pn, 'ps': 20})
    if not isinstance(data, dict):
        raise AppError('楼中楼接口返回结构异常。')
    return data


def _comment_note_cvids(raw: dict[str, Any]) -> list[str]:
    """仅识别评论本身显式嵌入/关联的视频笔记 ID。

    不通过整个视频笔记列表查找，不把普通评论文本中的 cv 链接当作笔记卡片。
    仅把识别出的 cvid 带入归档，不保存原始接口冗余字段。
    """
    content = raw.get('content') if isinstance(raw.get('content'), dict) else {}
    refs: set[str] = set()

    def add_id(value: Any) -> None:
        if isinstance(value, bool):
            return
        val = str(value).strip()
        if val.isdigit() and int(val) >= 1000:
            refs.add(str(int(val)))

    def scan_tagged(node: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                key_lower = str(key).lower()
                if key_lower in ('cvid', 'note_cvid', 'note_cvid_str'):
                    add_id(value)
                elif key_lower in ('note', 'rich_text_note', 'note_info'):
                    if isinstance(value, (dict, list)):
                        scan_tagged(value, depth + 1)
                elif isinstance(value, (dict, list)):
                    scan_tagged(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                scan_tagged(value, depth + 1)

    # 显式笔记字段，即使接口新增嵌套层次也保留识别能力。
    for key in ('note_cvid', 'cvid', 'note_info', 'rich_text_note', 'note'):
        value = raw.get(key)
        if key in ('note_cvid', 'cvid'):
            add_id(value)
        elif isinstance(value, (dict, list)):
            scan_tagged(value)
    for key in ('note_cvid', 'cvid', 'note_info', 'rich_text_note', 'note'):
        value = content.get(key)
        if key in ('note_cvid', 'cvid'):
            add_id(value)
        elif isinstance(value, (dict, list)):
            scan_tagged(value)

    # 可点击的评论区笔记卡片：其链接明确标记为「笔记」时才解析 cv。
    # 普通正文中的 cv 链接、普通专栏分享不算评论嵌入的视频笔记。
    def has_note_marker(node: Any) -> bool:
        if not isinstance(node, dict):
            return False
        for key in ('title', 'text_content', 'type_name', 'appName', 'name'):
            v = node.get(key)
            if isinstance(v, str) and ('笔记' in v or 'video note' in v.lower()):
                return True
        return False

    sources = [raw.get('card_label'), content.get('jump_url'), raw.get('note_card')]
    for obj in sources:
        if isinstance(obj, dict):
            candidates = (list(obj.items()) if obj is content.get('jump_url')
                          else [('', obj)])
            for label, item in candidates:
                if not isinstance(item, dict) or not ('笔记' in str(label) or has_note_marker(item)):
                    continue
                scan_tagged(item)
                for key in ('jump_url', 'appUrlSchema', 'url', 'link'):
                    link = item.get(key)
                    if isinstance(link, str):
                        for match in re.findall(r'(?<![\w])cv(\d{3,})', link, re.I):
                            add_id(match)
    return sorted(refs, key=int)


def _normalize_note(cvid: str, detail: dict[str, Any]) -> dict[str, Any]:
    """笔记正文只存一份富文本；图片和视频时间标记由 Reader 从 content 读取。"""
    value = detail.get('content')
    if isinstance(value, str):
        try:
            rich_content = json.loads(value)
        except json.JSONDecodeError as exc:
            raise AppError(f'视频笔记 cv{cvid} 正文不是有效的富文本 JSON，已保留断点。') from exc
    elif isinstance(value, (list, dict)):
        rich_content = value
    else:
        raise AppError(f'视频笔记 cv{cvid} 缺少富文本正文，已保留断点。')
    return {
        'cvid': cvid,
        'title': detail.get('title') or '',
        'content': rich_content,
    }


def _collect_comment_notes(http: BiliHttp, oid: str, cvids: set[str],
                           progress_path: Path, checkpoint: TaskState | None = None,
                           existing: dict[str, dict[str, Any]] | None = None
                           ) -> list[dict[str, Any]]:
    """只抓评论明确引用的笔记；每篇单独断点，正式归档只留精简数据。"""
    ids = sorted(cvids, key=int)
    if not ids:
        return []
    cached = existing or {}
    if progress_path.is_file():
        try:
            state = json.loads(progress_path.read_text(encoding='utf-8'))
            if (state.get('version') != 1 or str(state.get('oid')) != str(oid)
                    or not isinstance(state.get('details'), dict)):
                raise ValueError('bad note progress')
        except (ValueError, TypeError, OSError) as exc:
            raise AppError(f'评论关联笔记断点文件损坏，保留原文件：{progress_path}') from exc
    else:
        state = {'version': 1, 'oid': oid, 'details': {}}
    state['details'] = {str(k): v for k, v in state['details'].items()
                        if str(k) in cvids and isinstance(v, dict)}
    for idx, cvid in enumerate(ids, start=1):
        old = state['details'].get(cvid) or cached.get(cvid)
        # 暂时不可访问的笔记下次重新归档时仍可再次尝试。
        if isinstance(old, dict) and old.get('content') is not None:
            state['details'][cvid] = old
            continue
        check_rate_limit()
        if checkpoint:
            checkpoint.stage(f'评论关联笔记 {idx}/{len(ids)}（cv{cvid}）')
        try:
            detail = http.api('/x/note/publish/info', {'cvid': cvid})
        except AppError as exc:
            if 'code=79514' not in str(exc) and 'code=-404' not in str(exc):
                raise
            note = {'cvid': cvid, 'title': None, 'content': None,
                    'unavailable': True}
        else:
            if not isinstance(detail, dict):
                raise AppError(f'视频笔记 cv{cvid} 返回结构异常，已保留断点。')
            note = _normalize_note(cvid, detail)
        state['details'][cvid] = note
        json_atomic(progress_path, state)
        say(f'  评论关联笔记：{idx}/{len(ids)}（cv{cvid}，'
            f'{"不可访问" if note.get("unavailable") else "完成"}）。')
    notes = []
    for cv in ids:
        data = state['details'][cv]
        note = {'cvid': cv, 'title': data.get('title'), 'content': data.get('content')}
        if data.get('unavailable'):
            note['unavailable'] = True
        notes.append(note)
    return notes

def save_video_comments(http: BiliHttp, folder: Path, meta: dict[str, Any],
                        checkpoint: TaskState | None = None) -> int:
    """抓取当前可访问的完整评论区；原子交付一个 JSON，断点保存在隐藏目录。"""
    oid = str(meta.get('aid') or '')
    if not oid.isdigit() or not meta.get('bvid'):
        raise AppError('视频资料缺少 aid/bvid，无法获取评论。')
    dest, state_path, pages_path = _comment_paths(folder, meta)
    prior_doc: dict[str, Any] = {}
    if dest.is_file():
        try:
            prior_doc = json.loads(dest.read_text(encoding='utf-8'))
            if (not isinstance(prior_doc.get('comments'), list)
                    or not isinstance(prior_doc.get('video_notes'), list)
                    or 'last_update' not in prior_doc):
                raise ValueError('评论 JSON 不是第十一版数据格式，请先备份该文件')
        except (OSError, ValueError, TypeError) as exc:
            raise AppError(f'现有评论 JSON 无法读取，请先检查/备份：{dest.name}，未覆盖。') from exc
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding='utf-8'))
            if (state.get('version') != 1 or state.get('bvid') != meta['bvid']
                    or state.get('phase') not in ('main', 'nested')
                    or not isinstance(state.get('pages_committed'), int)
                    or state['pages_committed'] < 0
                    or not isinstance(state.get('root_ids'), list)
                    or not isinstance(state.get('root_index'), int)
                    or state['root_index'] < 0
                    or not isinstance(state.get('child_page'), int)
                    or state['child_page'] < 1):
                raise ValueError('invalid progress state')
            rows = _read_comment_pages(pages_path, state['pages_committed'])
            # 追加页日志可能比原子进度更新多出一行。只信任已确认的页数。
            if pages_path.is_file():
                with pages_path.open('w', encoding='utf-8') as file:
                    for page in rows:
                        file.write(json.dumps(page, ensure_ascii=False, separators=(',', ':')) + '\n')
            say(f'  继续评论分页进度：已保存 {len(rows)} 页。')
        except (OSError, ValueError, TypeError) as exc:
            raise AppError(f'评论进度文件损坏，未自动清理或覆盖：{state_path}') from exc
    else:
        state = {
            'version': 1, 'bvid': meta['bvid'],
            'phase': 'main', 'offset': '', 'pages_committed': 0,
            'root_ids': [], 'root_index': 0, 'child_page': 1,
            'started_at': dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        json_atomic(state_path, state)
        if pages_path.exists():
            pages_path.unlink()  # 孤立日志不算已提交页，不会影响旧的正式 JSON。
        rows = []
    known_main = {comment_rpid(r) for p in rows if p['phase'] == 'main'
                  for r in p['replies'] if isinstance(r, dict)}
    signer: dict[str, Any] = {}
    main_page_number = sum(1 for p in rows if p['phase'] == 'main')
    while state['phase'] == 'main':
        if main_page_number >= 10000:
            raise AppError('主评论翻页超过 10000 页，自动停止以防异常循环。')
        check_rate_limit()
        if checkpoint:
            checkpoint.stage(f'评论主楼第 {main_page_number + 1} 页')
        data = _comment_main_page(http, oid, state['offset'], signer)
        items = data.get('replies') or []
        if not isinstance(items, list):
            raise AppError('评论接口返回的主评论列表不是数组。')
        pinned_items = data.get('top_replies') or []
        if isinstance(pinned_items, dict):
            pinned_items = list(pinned_items.values())
        if not isinstance(pinned_items, list):
            pinned_items = []
        pinned = {comment_rpid(x) for x in pinned_items if isinstance(x, dict)}
        first = main_page_number == 0
        page_items = ([r for r in pinned_items if isinstance(r, dict)] if first else []) + [
            r for r in items if isinstance(r, dict)]
        newly_seen = {comment_rpid(x) for x in items if isinstance(x, dict)} - known_main
        end = data['cursor'].get('is_end') is True
        if items and not newly_seen and not end:
            raise AppError('主评论接口返回重复整页，防止漏页而停止；进度已保存。')
        if not items and not end:
            raise AppError('主评论接口返回空页但未声明结束；进度已保存。')
        pagination = data['cursor'].get('pagination_reply') or {}
        next_offset = pagination.get('next_offset') if isinstance(pagination, dict) else None
        if not end and (not isinstance(next_offset, str) or not next_offset):
            raise AppError('评论接口缺少下一页游标；为避免漏页已暂停。')
        _append_comment_page(pages_path, 'main', page_items, pinned_ids=pinned)
        state['pages_committed'] += 1
        rows.append({'phase': 'main', 'pinned': sorted(pinned), 'replies': page_items})
        known_main.update(newly_seen)
        main_page_number += 1
        state['offset'] = next_offset or ''
        if end:
            roots = {}
            for page in rows:
                if page['phase'] != 'main':
                    continue
                for reply in page['replies']:
                    if not isinstance(reply, dict) or not comment_rpid(reply):
                        continue
                    if int(reply.get('rcount') or 0) > 0 or reply.get('replies'):
                        roots[comment_rpid(reply)] = True
            state['root_ids'] = list(roots)
            state['phase'] = 'nested'
        json_atomic(state_path, state)
        say(f'  主评论：已读取 {len(known_main)} 条，第 {main_page_number} 页。')

    roots = state.get('root_ids') or []
    while state['root_index'] < len(roots):
        root_id = roots[state['root_index']]
        pn = int(state['child_page'])
        if pn > 10000:
            raise AppError(f'楼中楼 {root_id} 超过 10000 页，自动停止以防异常循环。')
        if checkpoint:
            checkpoint.stage(f'楼中楼 {state["root_index"] + 1}/{len(roots)} 第 {pn} 页')
        check_rate_limit()
        data = _comment_child_page(http, oid, root_id, pn)
        replies = data.get('replies') or []
        if not isinstance(replies, list):
            raise AppError('楼中楼接口返回的评论列表不是数组。')
        page_meta = data.get('page') if isinstance(data.get('page'), dict) else {}
        count = page_meta.get('count')
        # 优先使用接口返回的总数完成判定；未返回总数时，读取到空页才结束。
        try:
            total = int(count) if count is not None else None
        except (TypeError, ValueError):
            total = None
        if total and pn == 1 and not replies:
            raise AppError(f'评论 {root_id} 的楼中楼声明有 {total} 条，但第一页为空；保留进度。')
        prior_nested_ids = {comment_rpid(r)
                            for page in rows if page['phase'] == 'nested'
                            for r in page['replies'] if isinstance(r, dict)}
        if replies and all(comment_rpid(r) in prior_nested_ids for r in replies
                           if isinstance(r, dict)):
            raise AppError(f'楼中楼 {root_id} 返回重复页，为避免误判完整已暂停。')
        _append_comment_page(pages_path, 'nested', [r for r in replies if isinstance(r, dict)])
        state['pages_committed'] += 1
        rows.append({'phase': 'nested', 'pinned': [],
                     'replies': [r for r in replies if isinstance(r, dict)]})
        if total is not None and pn * 20 >= total:
            state['root_index'] += 1
            state['child_page'] = 1
        elif not replies:
            state['root_index'] += 1
            state['child_page'] = 1
        else:
            state['child_page'] = pn + 1
        json_atomic(state_path, state)
        say(f'  楼中楼：{state["root_index"]}/{len(roots)} 组已完成。')

    # 每一轮重新读取已可访问评论，用 rpid 合并历史记录；历史中已消失的保留。
    old_by_id = {str(c['rpid']): c for c in prior_doc.get('comments', [])
                 if isinstance(c, dict) and c.get('rpid')}
    old_count = len(old_by_id)
    merged: dict[str, dict[str, Any]] = {}
    pinned_rpid: str | None = None
    for page in rows:
        kind = page['phase']
        pinned = set(page.get('pinned') or [])
        for raw in page['replies']:
            if not isinstance(raw, dict) or not comment_rpid(raw):
                continue
            rid = comment_rpid(raw)
            if kind == 'main' and rid in pinned and pinned_rpid is None:
                pinned_rpid = rid
            merged[rid] = normalize_comment(raw, kind=kind)
    # 第一次枚举到的置顶可能再次出现在普通评论页：依然只保留一条记录。
    for rid, old in old_by_id.items():
        if rid not in merged:
            merged[rid] = old

    # 仅补评论里的笔记正文，绝不获取全视频的公开笔记列表。
    note_ids = {cv for item in merged.values() for cv in item.get('note_cvids', [])}
    cached_notes = {str(n['cvid']): n for n in prior_doc.get('video_notes', [])
                    if isinstance(n, dict) and str(n.get('cvid') or '') in note_ids}
    note_progress = state_path.with_name(state_path.name.replace('.state.json', '.comment-notes.json'))
    if checkpoint:
        checkpoint.stage('补齐评论区嵌入的视频笔记')
    # 失败就保留页日志及已抓笔记断点，绝不把不完整的新数据写为正式 JSON。
    notes = _collect_comment_notes(http, oid, note_ids, note_progress, checkpoint, cached_notes)
    counts = {
        'total': len(merged),
        'main': sum(1 for c in merged.values() if c.get('type') == 'main'),
        'nested': sum(1 for c in merged.values() if c.get('type') == 'nested'),
        'video_notes': len(notes),
    }
    payload = {
        'bvid': meta['bvid'],
        'last_update': dt.datetime.now(CHINA_TZ).strftime('%Y-%m-%d %H:%M:%S'),
        'pinned_rpid': pinned_rpid,
        'counts': counts,
        'comments': list(merged.values()),
        'video_notes': notes,
    }
    json_atomic(dest, payload)
    state_path.unlink(missing_ok=True)
    pages_path.unlink(missing_ok=True)
    note_progress.unlink(missing_ok=True)
    say(f'  已保存评论：{dest.name}（主评论 {counts["main"]} 条，'
        f'楼中楼 {counts["nested"]} 条，新增 {len(merged) - old_count} 条，'
        f'评论关联笔记 {counts["video_notes"]} 篇；图片均只保存 URL）')
    return 1

class Runner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.http = BiliHttp()
        self.includes = get_includes(args)
        self.kinds = get_kinds(args)
        self.qualities = get_quality_levels(args)
        self.parts_wanted = parse_requested_parts(args.parts)
        self.count_downloads = 0
        self.count_skips = 0
        self.count_fails = 0
        self.count_extras = 0

    def run_video(self, token: str, folder: Path, index: Index, *,
                  account_mode: bool, item_no: int = 1,
                  checkpoint: TaskState | None = None) -> None:
        check_rate_limit()
        say(f'\n[{item_no}] {token}：获取视频资料……')
        try:
            meta = self.http.view(token)
        except AppError as exc:
            if RUNTIME_ANONYMOUS and 'code=-101' in str(exc):
                # The first request may have turned on anonymous mode itself.
                meta = self.http.view(token)
            else:
                raise
        if not isinstance(meta, dict) or not meta.get('bvid') or not meta.get('title'):
            raise AppError('视频 API 未返回完整的 bvid/title')
        parts = parse_parts(meta)
        if not parts:
            raise AppError('视频缺少可用分 P/CID')
        chosen_parts = select_parts(parts, self.parts_wanted)
        if not chosen_parts:
            say('  没有需要下载的有效分 P。')
            return
        shown_id = token if not token.lower().startswith('bv') else str(meta['bvid'])
        multipart = len(parts) > 1
        tags: list[str] | None = None
        # Query tags only if a missing info JSON actually needs to be generated.
        if 'info' in self.includes:
            tags_needed = any(
                not (folder / (extra_stem(meta, shown_id, p, self.args.easymode,
                                         multipart) + '_info.json')).is_file()
                and not existing_extra(folder, meta, p, 'info', multipart)
                for p in chosen_parts)
            if tags_needed:
                try:
                    tags = self.http.tags(meta)
                except RateLimited:
                    raise
                except Exception as exc:
                    say(f'  标签获取失败：{exc}。info JSON 将留待后续补录。')
        for ordinal, part in enumerate(chosen_parts):
            if ordinal:
                sleep_between_parts()
            if checkpoint:
                checkpoint.stage('处理分P', part=part.number)
            say(f'  P{part.number}/{len(parts)}：{part.title}')
            url = f'https://www.bilibili.com/video/{meta["bvid"]}?p={part.number}'
            raw_info: dict[str, Any] | None = None
            vi: dict[str, Any] | None = None
            au: dict[str, Any] | None = None
            strict_checked: bool | None = None
            for quality in self.qualities:
                selected_kinds = list(self.kinds)
                # Non-account batches skip the *whole quality of this P* if any
                # existing media for this P/quality is found.
                if not account_mode:
                    old = find_old_media(folder, meta, part, quality, 'merged',
                                         strict_kind=False, multipart=multipart)
                    if old:
                        say(f'    已有相同 ID/画质文件，跳过此 P 的 {quality or "默认"} 档：{old.name}')
                        self.count_skips += len(selected_kinds)
                        continue
                    saved = [index.lookup(str(meta['bvid']), part.number, quality, k)
                             for k in selected_kinds]
                    if any(saved):
                        say(f'    去重记录显示已有文件，跳过此 P 的 {quality or "默认"} 档。')
                        self.count_skips += len(selected_kinds)
                        continue
                else:
                    missing = []
                    for kind in selected_kinds:
                        prior = index.lookup(str(meta['bvid']), part.number, quality, kind)
                        if not prior and not self.args.easymode:
                            prior = find_old_media(folder, meta, part, quality, kind,
                                                   strict_kind=True, multipart=multipart)
                        if prior:
                            self.count_skips += 1
                            say(f'    已存在 {kind}：{prior.name}')
                            index.record(str(meta['bvid']), part.number, quality, kind, prior)
                        else:
                            missing.append(kind)
                    selected_kinds = missing
                    if not selected_kinds:
                        continue
                if raw_info is None:
                    try:
                        if checkpoint:
                            checkpoint.stage('读取画质', part=part.number, quality=quality)
                        raw_info = run_retry(
                            lambda: self._extract(url), '读取视频可用画质')
                        vi = choose_video(raw_info, quality)
                        au = choose_audio(raw_info)
                    except RateLimited:
                        raise
                    except Exception as exc:
                        say(f'    获取媒体信息失败：{exc}')
                        self.count_fails += len(selected_kinds)
                        break
                else:
                    vi = choose_video(raw_info, quality)
                    au = choose_audio(raw_info)
                if not vi:
                    say(f'    画质 {quality or "highest"} 不可用，跳过（不自动降级）。')
                    self.count_skips += len(selected_kinds)
                    continue
                if quality == 'highest-strict':
                    if strict_checked is None:
                        strict_checked = check_highest_strict(raw_info, meta, part, vi)
                    if not strict_checked:
                        self.count_skips += len(selected_kinds)
                        continue
                for kind in selected_kinds:
                    try:
                        selector = format_selector(vi, au, kind)
                        if not selector:
                            say(f'    {kind} 没有可用媒体流，跳过。')
                            self.count_skips += 1
                            continue
                        stem = file_stem(meta, shown_id, part, quality, kind,
                                         easymode=self.args.easymode,
                                         multipart=multipart)
                        if self.args.easymode:
                            stem = allocate_easymode_stem(folder, stem, index,
                                                          str(meta['bvid']), part)
                        if checkpoint:
                            checkpoint.stage('下载媒体', part=part.number,
                                             quality=quality, kind=kind)
                        say(f'    下载 {kind}（{quality or "最高可用"}）……')
                        log_selected_formats(vi, au, kind)
                        completed = download_selected(raw_info, vi, au, kind, folder, stem)
                        index.record(str(meta['bvid']), part.number, quality, kind, completed)
                        self.count_downloads += 1
                        say(f'    完成：{completed.name}')
                    except RateLimited:
                        raise
                    except Exception as exc:
                        self.count_fails += 1
                        say(f'    下载失败：{exc}')
            # Extras are shared by quality and must also be filled in account mode.
            if self.includes:
                if checkpoint:
                    checkpoint.stage('保存附加资料', part=part.number)
                count, failed = write_extras(self.http, folder, meta, part,
                                             shown_id, self.includes, tags,
                                             self.args.easymode, multipart,
                                             is_first_part=(ordinal == 0))
                self.count_extras += count
                self.count_fails += failed
        # A video's comment area is shared by all P; archive it only once.
        if 'comments' in self.includes:
            if RUNTIME_ANONYMOUS and COOKIE_FILE.is_file():
                self.count_fails += 1
                say('  【评论未归档】当前登录凭据已过期，已切换匿名视频下载；'
                    '评论数据需要有效账号登录。请重新导入 Cookie 后重跑补全。')
                return
            try:
                if checkpoint:
                    checkpoint.stage('保存评论区数据')
                count = save_video_comments(self.http, folder, meta, checkpoint=checkpoint)
                self.count_extras += count
            except RateLimited:
                raise
            except Exception as exc:
                self.count_fails += 1
                say(f'  评论/笔记归档有未完成项：{exc}（保留断点，可重新运行补齐）')
                raise

    def _extract(self, url: str) -> dict[str, Any]:
        try:
            with new_ydl({'noplaylist': True}) as ydl:
                info = ydl.extract_info(url, download=False, process=False)
        except Exception as exc:
            check_rate_limit()
            # Only an explicit authentication failure justifies switching modes.
            if (COOKIE_FILE.is_file() and not RUNTIME_ANONYMOUS
                    and re.search(r'(?<!\d)-101(?!\d)', str(exc))):
                _use_anonymous_download('视频媒体接口返回 -101：登录凭据已失效。')
                with new_ydl({'noplaylist': True}) as ydl:
                    info = ydl.extract_info(url, download=False, process=False)
            else:
                raise
        if not isinstance(info, dict) or info.get('_type') in ('playlist', 'multi_video'):
            raise AppError('该 P 是非标准多媒体结构，暂不能安全选择单个画质。')
        if not info.get('formats'):
            raise AppError('没有找到可下载的媒体流；可能需要登录或视频已失效。')
        return info

    def summary(self) -> None:
        say('\n========== 本次结果 ==========')
        say(f'媒体文件完成：{self.count_downloads}；已有/不可用跳过：{self.count_skips}；'
            f'新保存附加文件：{self.count_extras}；失败：{self.count_fails}')
        say('==============================')


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--type', choices=TYPE_CHOICES, default='merged',
                        help='merged(默认：音视频合并)、video(纯视频)、audio(原始纯音频)、all(三种都下载)')
    parser.add_argument('--quality', choices=QUALITY_CHOICES,
                        help='不填则最高可用；highest-strict 要求网站声明的最高档；all 下载全部支持档位')
    parser.add_argument('--include', nargs='+', choices=INCLUDE_CHOICES, default=[],
                        help='bulletcomm(弹幕XML)、info(资料JSON)、cover(封面)、comments(评论与评论区关联笔记JSON；图片仅保存URL)、all')
    parser.add_argument('--easymode', action='store_true',
                        help='只下载默认最高画质的合并视频，文件名不含ID/画质，不保存其他资料')
    parser.add_argument('--hardmode', action='store_true',
                        help='等于 --type all --quality all --include all')
    parser.add_argument('--P', '--p', dest='parts', metavar='1,3,5',
                        help='只下载指定分 P，例如 --P 1,3,5；默认下载全部分P')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='bilibili_downloader.py',
        description='B站视频批量下载器（Python 3.10+，yt-dlp + ffmpeg）；所有输出位于脚本所在目录。',
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=('示例：\n'
                '  py bilibili_downloader.py download BV1xx411c7mD\n'
                '  py bilibili_downloader.py download av170001 --quality 1080p --P 1,3\n'
                '  py bilibili_downloader.py download-txt ids.txt --include cover info\n'
                '  py bilibili_downloader.py download BV1xx411c7mD --include comments\n'
                '  py bilibili_downloader.py download-user 123456 --hardmode\n'
                '  py bilibili_downloader.py download-list "https://space.bilibili.com/123/lists/456?type=season"\n'
                '  py bilibili_downloader.py resume\n'
                '  py bilibili_downloader.py session set cookies.txt\n'
                '  py bilibili_downloader.py session status\n'
                '  py bilibili_downloader.py session verify\n'))
    sub = parser.add_subparsers(dest='command', required=True)
    one = sub.add_parser('download', help='下载单个 AV/BV 视频（自动处理所有分P）')
    one.add_argument('video_id', help='AV/BV号或含该号的 B站视频 URL')
    add_options(one)
    txt = sub.add_parser('download-txt', help='读取 TXT 内所有 AV/BV 号，批量下载')
    txt.add_argument('filename', help='TXT 文件名；相对路径优先从脚本目录查找')
    add_options(txt)
    user = sub.add_parser('download-user', help='下载 UP 主 UID 下可列出的全部投稿')
    user.add_argument('uid', help='数字 UID')
    add_options(user)
    playlist = sub.add_parser('download-list', help='下载 B站收藏夹 / UP 主合集 / 视频列表（独立文件夹）')
    playlist.add_argument('url', help='收藏夹、合集、视频列表的完整链接；也支持 ml数字 收藏夹ID')
    add_options(playlist)
    resume = sub.add_parser('resume', help='从最近一次中断的批量任务断点继续（无需原 TXT）')
    resume.add_argument('task_id', nargs='?', default='latest',
                        help='默认恢复最近一项未完成任务；也可指定任务编号')
    session = sub.add_parser('session', help='导入、查看或清除登录 Cookie')
    sessions = session.add_subparsers(dest='session_command', required=True)
    setter = sessions.add_parser('set', help='导入 Netscape cookies.txt')
    setter.add_argument('cookiefile', help='原始 cookies.txt 文件路径')
    sessions.add_parser('status', help='检查本地 Cookie 和 SESSDATA 是否能发送给 API')
    sessions.add_parser('verify', help='向 B站 API 验证当前 Cookie 是否已登录')
    sessions.add_parser('clear', help='删除保存的 Cookie')
    return parser


def prepare_options(args: argparse.Namespace) -> None:
    if args.easymode and args.hardmode:
        raise AppError('--easymode 与 --hardmode 不能同时使用；本次未开始下载。')
    if args.hardmode:
        args.type = 'all'
        args.quality = 'all'
        args.include = ['all']
    if 'all' in args.include:
        args.include = ['all']
    if args.easymode:
        args.type = 'merged'
        args.quality = None
        args.include = []


def txt_file(path: str) -> Path:
    candidate = Path(path).expanduser()
    if candidate.is_absolute() and candidate.is_file():
        return candidate
    local = ROOT / path
    if local.is_file():
        return local
    if candidate.is_file():
        return candidate
    raise AppError(f'找不到 TXT 文件：{path}')


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == 'session':
            if args.session_command == 'set':
                session_set(args.cookiefile)
            elif args.session_command == 'status':
                session_status()
            elif args.session_command == 'verify':
                session_verify()
            else:
                session_clear()
            return 0
        if args.command == 'resume':
            prepare_download_login()
            task = TaskState.latest(args.task_id)
            return execute_task(task)
        prepare_options(args)
        prepare_download_login()
        if not has_ffmpeg() and args.type in ('all', 'merged'):
            say('提醒：系统未发现 ffmpeg/ffprobe。DASH 音视频合并将无法完成。')
        if args.command == 'download':
            ids = extract_ids(args.video_id)
            if len(ids) != 1:
                raise AppError('download 命令必须给出一个有效的 AV/BV 号。')
            target = ids[0]
            task = TaskState.existing(args.command, target, args)
            if task is None:
                task = TaskState.create(args.command, target, args, ids,
                                        DOWNLOAD, f'单视频：{target}')
        elif args.command == 'download-txt':
            # Existing task can resume even if GUI's temporary TXT was deleted.
            source_path = Path(args.filename).expanduser()
            if not source_path.is_absolute() and (ROOT / source_path).is_file():
                source_path = ROOT / source_path
            target = str(source_path.resolve())
            task = TaskState.existing(args.command, target, args)
            if task is None:
                path = txt_file(args.filename)
                ids = extract_ids(path.read_text(encoding='utf-8-sig'))
                if not ids:
                    raise AppError('TXT 文件中没有有效的 AV/BV 号。')
                say(f'TXT 共找到 {len(ids)} 个不重复的视频号。')
                task = TaskState.create(args.command, target, args, ids,
                                        DOWNLOAD, f'TXT：{path.name}（{len(ids)} 条）')
        elif args.command == 'download-user':
            if not args.uid.isdecimal() or int(args.uid) < 1:
                raise AppError('UID 必须是正整数。')
            uid = str(int(args.uid))
            task = TaskState.existing(args.command, uid, args)
            if task is None:
                http = BiliHttp()
                say(f'读取 UP 主 UID {uid} 的账号资料……')
                card = http.card(uid)
                say('枚举 UP 主投稿列表（可能有很多页）……')
                ids = list_user_videos(uid)
                if not ids:
                    say('UP 主投稿列表为空，或网站没有提供可访问的视频。')
                if not isinstance(card.get('video_count'), int) or card['video_count'] < len(ids):
                    card['video_count'] = len(ids)
                folder = user_folder(uid, str(card['name']))
                # A risk-control signal during snapshot saving must still abort.
                if not args.easymode:
                    try:
                        save_user_snapshot(http, folder, card)
                    except RateLimited:
                        raise
                    except Exception as exc:
                        say(f'  用户资料快照失败：{exc}')
                task = TaskState.create(args.command, uid, args, ids, folder,
                                        f'UP 主：{card["name"]}[{uid}]（{len(ids)} 条）')
                say(f'找到 {len(ids)} 条不重复投稿，保存目录：{folder}')
        elif args.command == 'download-list':
            ref = parse_playlist_ref(args.url)
            # Canonical identity means old/new page styles share one checkpoint.
            target = ref.key
            task = TaskState.existing(args.command, target, args) if ref.kind != 'auto' else None
            if task is None:
                http = BiliHttp()
                say(f'读取 B站列表：{args.url}')
                ref, title, ids, skipped = list_playlist_videos(http, ref)
                if not ids:
                    raise AppError('此列表没有可访问的视频条目，未创建空下载任务。')
                target = ref.key
                # Auto links may resolve to a previous named task.
                task = TaskState.existing(args.command, target, args)
                if task is None:
                    folder = playlist_folder(ref, title)
                    save_playlist_manifest(folder, ref, title, ids, skipped)
                    task = TaskState.create(args.command, target, args, ids, folder,
                                            f'{title}（{len(ids)} 条）')
                    say(f'保存到独立列表目录：{folder}')
        else:
            raise AppError('不支持的任务类型')
        return execute_task(task)
    except RateLimited as exc:
        say('【安全终止】检测到限流/风控，已立即停止。触发于任务初始化阶段：' + str(exc))
        return 3
    except AppError as exc:
        say('错误：' + str(exc))
        return 2
    except KeyboardInterrupt:
        say('\n已由用户中止。完成的文件和进度记录保留，可下次继续。')
        return 130
    except Exception as exc:
        say(f'运行出错：{type(exc).__name__}: {exc}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
