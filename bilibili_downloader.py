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
COOKIE_DIR = ROOT / '.bilibili_session'
COOKIE_FILE = COOKIE_DIR / 'cookies.txt'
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
INCLUDE_CHOICES = ['bulletcomm', 'info', 'cover', 'all']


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


def get_cookie_jar() -> http.cookiejar.MozillaCookieJar:
    jar = http.cookiejar.MozillaCookieJar(str(COOKIE_FILE))
    if COOKIE_FILE.is_file():
        try:
            jar.load(ignore_discard=True, ignore_expires=False)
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
    cookies = list(jar)
    if not cookies:
        raise AppError('Cookie 文件没有可解析的 Cookie。')
    if not any('bilibili.com' in c.domain.lower() for c in cookies):
        raise AppError('Cookie 文件里没有 bilibili.com 域名的数据。')
    COOKIE_DIR.mkdir(exist_ok=True)
    # Keep a dedicated Netscape jar. Do not echo any authentication secrets.
    jar.save(str(COOKIE_FILE), ignore_discard=True, ignore_expires=True)
    try:
        COOKIE_FILE.chmod(0o600)
    except OSError:
        pass
    say(f'已导入 {len(cookies)} 条 Cookie。已保存在脚本旁的私有目录中。')
    say('请勿公开或上传 .bilibili_session 文件夹。')


def session_status() -> None:
    if not COOKIE_FILE.is_file():
        say('当前没有导入 Cookie。可运行：session set cookies.txt')
        return
    jar = get_cookie_jar()
    cookies = list(jar)
    sess = [c for c in cookies if c.name == 'SESSDATA' and 'bilibili' in c.domain]
    say(f'已导入 Cookie：{len(cookies)} 条；有效 SESSDATA：{"有" if sess else "没有或已过期"}。')
    say('注意：本地存在 Cookie 不代表网站一定仍承认登录状态。')


def session_clear() -> None:
    if COOKIE_FILE.exists():
        COOKIE_FILE.unlink()
        say('已清除本地保存的 Cookie。')
    else:
        say('当前没有保存的 Cookie。')


class BiliHttp:
    def __init__(self) -> None:
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(get_cookie_jar()))

    def get(self, url: str, *, referer: str | None = None) -> tuple[bytes, str]:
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
    if COOKIE_FILE.is_file():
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
        return {'bulletcomm', 'info', 'cover'}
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
    return {key: getattr(args, key) for key in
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
                    or doc.get('command') not in {'download', 'download-txt', 'download-user'}):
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
        meta = self.http.view(token)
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

    def _extract(self, url: str) -> dict[str, Any]:
        with new_ydl({'noplaylist': True}) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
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
                        help='bulletcomm(弹幕XML)、info(资料JSON)、cover(封面)、all')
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
                '  py bilibili_downloader.py download-user 123456 --hardmode\n'
                '  py bilibili_downloader.py resume\n'
                '  py bilibili_downloader.py session set cookies.txt\n'
                '  py bilibili_downloader.py session status\n'))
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
    resume = sub.add_parser('resume', help='从最近一次中断的批量任务断点继续（无需原 TXT）')
    resume.add_argument('task_id', nargs='?', default='latest',
                        help='默认恢复最近一项未完成任务；也可指定任务编号')
    session = sub.add_parser('session', help='导入、查看或清除登录 Cookie')
    sessions = session.add_subparsers(dest='session_command', required=True)
    setter = sessions.add_parser('set', help='导入 Netscape cookies.txt')
    setter.add_argument('cookiefile', help='原始 cookies.txt 文件路径')
    sessions.add_parser('status', help='查看 Cookie 是否存在（不输出 Cookie 内容）')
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
            else:
                session_clear()
            return 0
        if args.command == 'resume':
            task = TaskState.latest(args.task_id)
            return execute_task(task)
        prepare_options(args)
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
