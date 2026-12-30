"""早安咖啡聊世界 — 全平台媒體監看儀表板 (Zero-dependency local web dashboard).

Runs a local-only HTTP server (127.0.0.1:8787) using Python standard library only.
Tokens stay strictly in local .env / youtube_token.json and are never exposed to the browser.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
YT_TOKEN_PATH = BASE_DIR / "youtube_token.json"
TW_TZ = timezone(timedelta(hours=8))

OP3_GUID_DEFAULT = "60396624-eba9-5973-a160-a540486b669d"
SPOTIFY_URL_DEFAULT = "https://open.spotify.com/show/4bNAwvmj5kiXmhtFTJ7jWq"
APPLE_URL_DEFAULT = "https://podcasts.apple.com/tw/podcast/id6850977836"
KKBOX_URL_DEFAULT = "https://podcast.kkbox.com/tw/channel/-ru1cWUzZ9e7Je-MbG"
PODCAST_BASE_DEFAULT = "https://orangestudiogo.github.io/morning-radio"


def load_env_file() -> Dict[str, str]:
    env: Dict[str, str] = {}
    if ENV_PATH.exists():
        for raw in ENV_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    for k, v in os.environ.items():
        env.setdefault(k, v)
    return env


def _http_get_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 12) -> Any:
    hdrs = {"User-Agent": "MorningRadioDashboard/1.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _http_post_json(url: str, data: Dict[str, str], timeout: int = 12) -> Any:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": "MorningRadioDashboard/1.0",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _fmt_iso_tw(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        s = iso_str.replace("Z", "+00:00")
        # Handle "+0000" style from Meta API
        if re.search(r"[+-]\d{4}$", s):
            s = s[:-2] + ":" + s[-2:]
        dt = datetime.fromisoformat(s).astimezone(TW_TZ)
        return dt.strftime("%m/%d %H:%M")
    except Exception:
        return iso_str[:16]


def _fmt_yt_duration(dur: str) -> str:
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", dur or "")
    if not m:
        return dur or ""
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    if h:
        return f"{h}:{mi:02d}:{s:02d}"
    return f"{mi}:{s:02d}"


def _yt_duration_seconds(dur: str) -> int:
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", dur or "")
    if not m:
        return 0
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + s


# ── 1. YouTube Data API v3 (stdlib OAuth refresh) ─────────────────────

def fetch_youtube_stats() -> Dict[str, Any]:
    if not YT_TOKEN_PATH.exists():
        return {"ok": False, "error": "找不到 youtube_token.json"}
    try:
        tok = json.loads(YT_TOKEN_PATH.read_text(encoding="utf-8"))
        refreshed = _http_post_json(
            tok.get("token_uri", "https://oauth2.googleapis.com/token"),
            {
                "client_id": tok["client_id"],
                "client_secret": tok["client_secret"],
                "refresh_token": tok["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        access_token = refreshed["access_token"]
        hdr = {"Authorization": f"Bearer {access_token}"}

        ch_res = _http_get_json(
            "https://www.googleapis.com/youtube/v3/channels?part=snippet,contentDetails,statistics&mine=true",
            headers=hdr,
        )
        ch = ch_res["items"][0]
        st_ch = ch["statistics"]
        uploads_id = ch["contentDetails"]["relatedPlaylists"]["uploads"]

        pl_res = _http_get_json(
            f"https://www.googleapis.com/youtube/v3/playlistItems?part=contentDetails&playlistId={urllib.parse.quote(uploads_id)}&maxResults=24",
            headers=hdr,
        )
        vids = [it["contentDetails"]["videoId"] for it in pl_res.get("items", [])]
        videos: List[Dict[str, Any]] = []
        long_views = 0
        short_views = 0
        long_count = 0
        short_count = 0

        if vids:
            v_res = _http_get_json(
                f"https://www.googleapis.com/youtube/v3/videos?part=snippet,contentDetails,statistics,status&id={','.join(vids)}",
                headers=hdr,
            )
            for it in v_res.get("items", []):
                stat = it.get("status", {})
                if stat.get("privacyStatus") != "public":
                    continue
                sn = it["snippet"]
                st = it.get("statistics", {})
                cd = it.get("contentDetails", {})
                dur_raw = cd.get("duration", "")
                dur_sec = _yt_duration_seconds(dur_raw)
                title = sn.get("title", "")
                is_short = ("#Shorts" in title) or (0 < dur_sec <= 65)
                views = int(st.get("viewCount", 0))
                likes = int(st.get("likeCount", 0))
                comments = int(st.get("commentCount", 0))
                if is_short:
                    short_views += views
                    short_count += 1
                else:
                    long_views += views
                    long_count += 1
                thumbs = sn.get("thumbnails", {})
                thumb_url = (thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
                videos.append({
                    "id": it["id"],
                    "title": title,
                    "kind": "SHORT" if is_short else "LONG",
                    "published": _fmt_iso_tw(sn.get("publishedAt", "")),
                    "duration": _fmt_yt_duration(dur_raw),
                    "views": views,
                    "likes": likes,
                    "comments": comments,
                    "like_rate": round((likes / views * 100.0), 1) if views else 0.0,
                    "thumb": thumb_url,
                    "url": f"https://www.youtube.com/shorts/{it['id']}" if is_short else f"https://www.youtube.com/watch?v={it['id']}",
                })

        return {
            "ok": True,
            "channel_title": ch["snippet"].get("title", "早安咖啡聊世界"),
            "channel_id": ch["id"],
            "subscribers": int(st_ch.get("subscriberCount", 0)),
            "total_views": int(st_ch.get("viewCount", 0)),
            "video_count": int(st_ch.get("videoCount", 0)),
            "recent_long_views": long_views,
            "recent_short_views": short_views,
            "recent_long_count": long_count,
            "recent_short_count": short_count,
            "videos": videos,
            "studio_url": f"https://studio.youtube.com/channel/{ch['id']}/analytics/tab-overview/period-default",
            "channel_url": f"https://www.youtube.com/channel/{ch['id']}",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── 2. OP3 Podcast Analytics (Spotify / Apple / KKBOX / Web) ─────────

def _sum_nested_numbers(obj: Any) -> int:
    if isinstance(obj, bool):
        return 0
    if isinstance(obj, (int, float)):
        return int(obj)
    if isinstance(obj, list):
        return sum(_sum_nested_numbers(x) for x in obj)
    if isinstance(obj, dict):
        return sum(_sum_nested_numbers(v) for v in obj.values())
    return 0


def fetch_op3_stats(env: Dict[str, str]) -> Dict[str, Any]:
    guid = env.get("PODCAST_GUID", OP3_GUID_DEFAULT).strip() or OP3_GUID_DEFAULT
    op3_url = f"https://op3.dev/show/{guid}"
    base_url = env.get("PODCAST_BASE_URL", PODCAST_BASE_DEFAULT).rstrip("/")
    links = {
        "op3": op3_url,
        "spotify": env.get("SPOTIFY_SHOW_URL", SPOTIFY_URL_DEFAULT),
        "apple": env.get("APPLE_PODCAST_URL", APPLE_URL_DEFAULT),
        "kkbox": KKBOX_URL_DEFAULT,
        "web": f"{base_url}/listen.html",
        "spotify_studio": "https://creators.spotify.com/",
        "apple_studio": "https://podcastsconnect.apple.com/",
        "kkbox_studio": "https://podcaster.kkbox.com/",
    }
    try:
        req = urllib.request.Request(op3_url, headers={"User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="replace")
        m = re.search(r"const initialData\s*=\s*(\{.*\})", html, re.S)
        if not m:
            return {"ok": False, "error": "OP3 頁面格式變動，請直接點開 OP3 網頁查看", "links": links}

        obj, _ = json.JSONDecoder().raw_decode(m.group(1))
        show_obj = obj.get("showObj") or {}
        stats_obj = obj.get("statsObj") or {}

        hourly_dl = stats_obj.get("hourlyDownloads") or {}
        ep_hourly = stats_obj.get("episodeHourlyDownloads") or {}
        monthly_dim = stats_obj.get("monthlyDimensionDownloads") or {}

        total_downloads = _sum_nested_numbers(hourly_dl)
        ep_dl_map: Dict[str, int] = {}
        if isinstance(ep_hourly, dict):
            for eid, val in ep_hourly.items():
                ep_dl_map[eid] = _sum_nested_numbers(val)
        if total_downloads == 0 and ep_dl_map:
            total_downloads = sum(ep_dl_map.values())

        # Extract app/platform breakdown if available in latest month
        app_breakdown: List[Dict[str, Any]] = []
        if isinstance(monthly_dim, dict) and monthly_dim:
            latest_m = sorted(monthly_dim.keys())[-1]
            dims = monthly_dim.get(latest_m) or {}
            if isinstance(dims, dict):
                apps = dims.get("appName") or dims.get("deviceName") or {}
                if isinstance(apps, dict):
                    for name, cnt in sorted(apps.items(), key=lambda kv: _sum_nested_numbers(kv[1]), reverse=True)[:8]:
                        app_breakdown.append({"name": name, "downloads": _sum_nested_numbers(cnt)})

        episodes: List[Dict[str, Any]] = []
        for ep in (show_obj.get("episodes") or [])[:12]:
            eid = ep.get("id", "")
            title = ep.get("title", "")
            pub = _fmt_iso_tw(ep.get("pubdate", "") or ep.get("published", ""))
            episodes.append({
                "id": eid,
                "title": title,
                "published": pub,
                "downloads": ep_dl_map.get(eid, 0),
            })

        return {
            "ok": True,
            "title": show_obj.get("title", "早安咖啡聊世界"),
            "guid": guid,
            "indexed_episodes": len(show_obj.get("episodes") or []),
            "total_downloads": total_downloads,
            "app_breakdown": app_breakdown,
            "episodes": episodes,
            "links": links,
        }
    except Exception as e:
        return {"ok": False, "error": str(e), "links": links}


# ── 3. Threads Graph API (per-post views + account insights) ─────────

def fetch_threads_stats(env: Dict[str, str]) -> Dict[str, Any]:
    th_id = env.get("THREADS_USER_ID", "").strip()
    th_tok = env.get("THREADS_ACCESS_TOKEN", "").strip()
    if not th_id or not th_tok:
        return {"ok": False, "error": "尚未在 .env 設定 THREADS_USER_ID / THREADS_ACCESS_TOKEN"}
    try:
        user = _http_get_json(f"https://graph.threads.net/v1.0/{th_id}?fields=username&access_token={urllib.parse.quote(th_tok)}")
        username = user.get("username", "orangestudiogo")

        # Account insights (last few days)
        ins_url = f"https://graph.threads.net/v1.0/{th_id}/threads_insights?metric=views,likes,replies,followers_count&access_token={urllib.parse.quote(th_tok)}"
        ins = _http_get_json(ins_url)
        followers = 0
        daily_views: List[Dict[str, Any]] = []
        for item in ins.get("data", []):
            name = item.get("name")
            if name == "followers_count":
                followers = int((item.get("total_value") or {}).get("value", 0))
            elif name == "views":
                for v in item.get("values", []):
                    daily_views.append({
                        "date": (v.get("end_time") or "")[:10],
                        "views": int(v.get("value", 0)),
                    })

        # Recent posts + per-post insights in parallel
        posts_res = _http_get_json(
            f"https://graph.threads.net/v1.0/{th_id}/threads?fields=id,text,timestamp,permalink&limit=10&access_token={urllib.parse.quote(th_tok)}"
        )
        raw_posts = posts_res.get("data", [])

        def _fetch_post_metrics(p: Dict[str, Any]) -> Dict[str, Any]:
            pid = p["id"]
            m = {"views": 0, "likes": 0, "replies": 0, "reposts": 0}
            try:
                pi = _http_get_json(
                    f"https://graph.threads.net/v1.0/{pid}/insights?metric=views,likes,replies,reposts&access_token={urllib.parse.quote(th_tok)}",
                    timeout=8,
                )
                for d in pi.get("data", []):
                    vals = d.get("values") or []
                    if vals:
                        m[d["name"]] = int(vals[0].get("value", 0))
            except Exception:
                pass
            txt = (p.get("text") or "").strip()
            first_line = txt.splitlines()[0] if txt else "(無文字)"
            return {
                "id": pid,
                "title": first_line[:90],
                "published": _fmt_iso_tw(p.get("timestamp", "")),
                "url": p.get("permalink", f"https://www.threads.net/@{username}"),
                **m,
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            posts = list(ex.map(_fetch_post_metrics, raw_posts))

        total_post_views = sum(p["views"] for p in posts)
        total_likes = sum(p["likes"] for p in posts)
        total_replies = sum(p["replies"] for p in posts)

        return {
            "ok": True,
            "username": username,
            "followers": followers,
            "post_count": len(posts),
            "total_post_views": total_post_views,
            "total_likes": total_likes,
            "total_replies": total_replies,
            "daily_views": daily_views,
            "posts": posts,
            "profile_url": f"https://www.threads.net/@{username}",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── 4. Instagram Business Account (Meta Graph API) ───────────────────

def fetch_instagram_stats(env: Dict[str, str]) -> Dict[str, Any]:
    ig_id = env.get("META_IG_USER_ID", "").strip()
    fb_tok = env.get("META_FB_PAGE_TOKEN", "").strip()
    if not ig_id or not fb_tok:
        return {"ok": False, "error": "尚未設定 META_IG_USER_ID / META_FB_PAGE_TOKEN"}
    try:
        acct = _http_get_json(
            f"https://graph.facebook.com/v22.0/{ig_id}?fields=username,followers_count,media_count&access_token={urllib.parse.quote(fb_tok)}"
        )
        media_res = _http_get_json(
            f"https://graph.facebook.com/v22.0/{ig_id}/media?fields=id,caption,timestamp,like_count,comments_count,media_type,permalink&limit=8&access_token={urllib.parse.quote(fb_tok)}"
        )
        items = []
        for m in media_res.get("data", []):
            cap = (m.get("caption") or "").strip()
            first_line = cap.splitlines()[0] if cap else "(Reels)"
            items.append({
                "id": m["id"],
                "title": first_line[:80],
                "published": _fmt_iso_tw(m.get("timestamp", "")),
                "likes": int(m.get("like_count", 0)),
                "comments": int(m.get("comments_count", 0)),
                "type": m.get("media_type", "VIDEO"),
                "url": m.get("permalink", f"https://www.instagram.com/{acct.get('username', 'orangestudiogo')}/"),
            })
        username = acct.get("username", "orangestudiogo")
        return {
            "ok": True,
            "username": username,
            "followers": int(acct.get("followers_count", 0)),
            "media_count": int(acct.get("media_count", 0)),
            "items": items,
            "insights_note": "單支 Reels 播放數需至 IG App 或 Meta Business Suite 查看（目前 token 未開 insights 權限）",
            "profile_url": f"https://www.instagram.com/{username}/",
            "studio_url": "https://business.facebook.com/latest/insights/content",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── 5. Facebook Page Reels (Meta Graph API) ──────────────────────────

def fetch_facebook_stats(env: Dict[str, str]) -> Dict[str, Any]:
    fb_id = env.get("META_FB_PAGE_ID", "").strip()
    fb_tok = env.get("META_FB_PAGE_TOKEN", "").strip()
    if not fb_id or not fb_tok:
        return {"ok": False, "error": "尚未設定 META_FB_PAGE_ID / META_FB_PAGE_TOKEN"}
    try:
        page = _http_get_json(
            f"https://graph.facebook.com/v22.0/{fb_id}?fields=name,followers_count,fan_count,link&access_token={urllib.parse.quote(fb_tok)}"
        )
        reels_res = _http_get_json(
            f"https://graph.facebook.com/v22.0/{fb_id}/video_reels?fields=id,description,created_time,permalink_url&limit=8&access_token={urllib.parse.quote(fb_tok)}"
        )
        items = []
        for r in reels_res.get("data", []):
            desc = (r.get("description") or "").strip()
            first_line = desc.splitlines()[0] if desc else "(Facebook Reel)"
            perm = r.get("permalink_url", "")
            if perm and perm.startswith("/"):
                perm = "https://www.facebook.com" + perm
            items.append({
                "id": r["id"],
                "title": first_line[:80],
                "published": _fmt_iso_tw(r.get("created_time", "")),
                "url": perm or f"https://www.facebook.com/reel/{r['id']}",
            })
        return {
            "ok": True,
            "name": page.get("name", "早安咖啡聊世界"),
            "page_id": fb_id,
            "followers": int(page.get("followers_count", 0)),
            "fans": int(page.get("fan_count", 0)),
            "reel_count": len(items),
            "items": items,
            "insights_note": "單支 Reels 播放數需至 Meta Business Suite 洞察報告查看（目前 token 未開 read_insights）",
            "page_url": page.get("link") or f"https://www.facebook.com/{fb_id}",
            "studio_url": f"https://business.facebook.com/latest/insights/overview?asset_id={fb_id}",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── Aggregator with short TTL cache ──────────────────────────────────

_CACHE_LOCK = threading.Lock()
_CACHE_DATA: Optional[Dict[str, Any]] = None
_CACHE_TS: float = 0.0
CACHE_TTL_SECONDS = 45.0


def collect_all_stats(force: bool = False) -> Dict[str, Any]:
    global _CACHE_DATA, _CACHE_TS
    with _CACHE_LOCK:
        if not force and _CACHE_DATA is not None and (time.time() - _CACHE_TS) < CACHE_TTL_SECONDS:
            return _CACHE_DATA

    env = load_env_file()
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        f_yt = ex.submit(fetch_youtube_stats)
        f_op3 = ex.submit(fetch_op3_stats, env)
        f_th = ex.submit(fetch_threads_stats, env)
        f_ig = ex.submit(fetch_instagram_stats, env)
        f_fb = ex.submit(fetch_facebook_stats, env)

        payload = {
            "updated_at": datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S (UTC+8)"),
            "youtube": f_yt.result(),
            "podcast": f_op3.result(),
            "threads": f_th.result(),
            "instagram": f_ig.result(),
            "facebook": f_fb.result(),
        }

    with _CACHE_LOCK:
        _CACHE_DATA = payload
        _CACHE_TS = time.time()
    return payload


# ── Frontend HTML (Single-file clean dark dashboard) ─────────────────

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh-Hant-TW">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>早安咖啡聊世界｜全平台媒體監看中心</title>
<style>
  :root {
    --bg: #0b1120;
    --panel: #111a2e;
    --panel-2: #17233d;
    --border: rgba(148, 163, 184, 0.16);
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --yt: #ef4444;
    --pod: #a855f7;
    --th: #e2e8f0;
    --ig: #ec4899;
    --fb: #3b82f6;
    --green: #22c55e;
    --amber: #f59e0b;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
    background: radial-gradient(circle at top right, #172554 0%, var(--bg) 45%);
    color: var(--text);
    min-height: 100vh;
    padding: 24px 20px 60px;
  }
  .wrap { max-width: 1280px; margin: 0 auto; }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 16px; margin-bottom: 24px; padding-bottom: 18px;
    border-bottom: 1px solid var(--border);
  }
  .brand h1 { margin: 0; font-size: 1.55rem; letter-spacing: 0.02em; display: flex; align-items: center; gap: 10px; }
  .brand .sub { color: var(--muted); font-size: 0.88rem; margin-top: 4px; }
  .actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .btn {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    padding: 8px 14px; border-radius: 10px; cursor: pointer; font-size: 0.88rem;
    text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
    transition: all 0.15s ease;
  }
  .btn:hover { border-color: var(--accent); background: #1e2e4f; }
  .btn-primary { background: #0284c7; border-color: #38bdf8; color: #fff; font-weight: 600; }
  .btn-primary:hover { background: #0369a1; }
  .btn:disabled { opacity: 0.55; cursor: wait; }
  .updated { color: var(--muted); font-size: 0.82rem; }

  /* KPI Grid */
  .kpi-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(225px, 1fr));
    gap: 14px; margin-bottom: 26px;
  }
  .kpi {
    background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
    padding: 16px 18px; position: relative; overflow: hidden;
    display: flex; flex-direction: column; justify-content: space-between;
  }
  .kpi::before {
    content: ""; position: absolute; top: 0; left: 0; right: 0; height: 3px;
    background: var(--bar-color, var(--accent));
  }
  .kpi-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
  .kpi-label { font-size: 0.86rem; font-weight: 600; color: var(--muted); }
  .badge {
    font-size: 0.72rem; padding: 2px 8px; border-radius: 999px;
    background: rgba(56, 189, 248, 0.14); color: var(--accent);
  }
  .badge-ok { background: rgba(34, 197, 94, 0.15); color: #4ade80; }
  .badge-warn { background: rgba(245, 158, 11, 0.15); color: #fbbf24; }
  .kpi-main { font-size: 1.9rem; font-weight: 700; line-height: 1.15; margin-bottom: 6px; }
  .kpi-sub { font-size: 0.82rem; color: var(--muted); line-height: 1.45; }
  .kpi-links { margin-top: 12px; display: flex; flex-wrap: wrap; gap: 6px; }
  .chip {
    font-size: 0.75rem; padding: 4px 9px; border-radius: 8px;
    background: var(--panel-2); color: #cbd5e1; text-decoration: none;
    border: 1px solid var(--border); transition: border-color 0.15s;
  }
  .chip:hover { border-color: var(--accent); color: #fff; }

  /* Sections */
  .section {
    background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
    padding: 18px 20px; margin-bottom: 20px;
  }
  .section-head {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 10px; margin-bottom: 14px;
  }
  .section-head h2 { margin: 0; font-size: 1.12rem; display: flex; align-items: center; gap: 8px; }
  .tabs { display: flex; gap: 6px; }
  .tab {
    background: var(--panel-2); color: var(--muted); border: 1px solid var(--border);
    padding: 5px 12px; border-radius: 8px; cursor: pointer; font-size: 0.82rem;
  }
  .tab.active { background: #0284c7; color: #fff; border-color: #38bdf8; }

  /* Tables */
  .table-wrap { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  th {
    text-align: left; color: var(--muted); font-weight: 600; font-size: 0.78rem;
    padding: 8px 10px; border-bottom: 1px solid var(--border); white-space: nowrap;
  }
  td { padding: 10px; border-bottom: 1px solid rgba(148, 163, 184, 0.08); vertical-align: middle; }
  tr:hover td { background: rgba(255, 255, 255, 0.025); }
  .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .title-cell { display: flex; align-items: center; gap: 10px; min-width: 260px; }
  .thumb { width: 64px; height: 36px; object-fit: cover; border-radius: 6px; flex-shrink: 0; background: #0f172a; }
  .link { color: var(--text); text-decoration: none; font-weight: 500; }
  .link:hover { color: var(--accent); text-decoration: underline; }
  .tag-short { background: rgba(239, 68, 68, 0.16); color: #f87171; padding: 2px 7px; border-radius: 6px; font-size: 0.74rem; font-weight: 600; }
  .tag-long { background: rgba(56, 189, 248, 0.16); color: #38bdf8; padding: 2px 7px; border-radius: 6px; font-size: 0.74rem; font-weight: 600; }
  .bar-bg { width: 90px; height: 6px; background: #1e293b; border-radius: 999px; overflow: hidden; display: inline-block; vertical-align: middle; margin-right: 6px; }
  .bar-fill { height: 100%; background: linear-gradient(90deg, #38bdf8, #818cf8); border-radius: 999px; }

  .two-col { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 20px; }
  .note {
    font-size: 0.8rem; color: var(--muted); background: rgba(148, 163, 184, 0.08);
    padding: 8px 12px; border-radius: 8px; margin-bottom: 12px;
  }
  .err { color: #fca5a5; font-size: 0.86rem; padding: 8px 0; }
  .loading { text-align: center; padding: 48px 0; color: var(--muted); font-size: 1rem; }
  @media (max-width: 600px) {
    .two-col { grid-template-columns: 1fr; }
    .thumb { display: none; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <h1>☕ 早安咖啡聊世界｜全平台媒體監看中心</h1>
      <div class="sub">YouTube 長片 & Shorts・Podcast (Spotify / Apple / KKBOX / OP3)・Threads・Instagram・Facebook</div>
    </div>
    <div class="actions">
      <span class="updated" id="updatedAt">載入中...</span>
      <label class="btn" style="cursor:pointer;">
        <input type="checkbox" id="autoRefresh" checked style="accent-color:#38bdf8;" /> 每 5 分鐘自動更新
      </label>
      <button class="btn btn-primary" id="refreshBtn" onclick="loadData(true)">🔄 立即更新</button>
    </div>
  </header>

  <div id="app"><div class="loading">正在即時同步 5 大平台數據，請稍候 2～3 秒...</div></div>
</div>

<script>
let STATE = null;
let YT_FILTER = 'ALL';
let AUTO_TIMER = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmt(n) {
  return Number(n || 0).toLocaleString('zh-TW');
}

function renderKPIs(d) {
  const yt = d.youtube || {};
  const pod = d.podcast || {};
  const th = d.threads || {};
  const ig = d.instagram || {};
  const fb = d.facebook || {};

  return `<div class="kpi-grid">
    <div class="kpi" style="--bar-color: var(--yt)">
      <div>
        <div class="kpi-head">
          <span class="kpi-label">▶ YouTube</span>
          <span class="badge ${yt.ok ? 'badge-ok' : 'badge-warn'}">${yt.ok ? '即時同步' : '異常'}</span>
        </div>
        ${yt.ok ? `
          <div class="kpi-main">${fmt(yt.total_views)} <span style="font-size:0.9rem;color:var(--muted);font-weight:500;">總觀看</span></div>
          <div class="kpi-sub">訂閱 <b>${fmt(yt.subscribers)}</b>・公開影片 <b>${fmt(yt.video_count)}</b><br/>近期長片 ${fmt(yt.recent_long_views)} 次 / Shorts ${fmt(yt.recent_short_views)} 次</div>
        ` : `<div class="err">${esc(yt.error)}</div>`}
      </div>
      <div class="kpi-links">
        ${yt.studio_url ? `<a class="chip" href="${esc(yt.studio_url)}" target="_blank">YouTube Studio ↗</a>` : ''}
        ${yt.channel_url ? `<a class="chip" href="${esc(yt.channel_url)}" target="_blank">頻道首頁 ↗</a>` : ''}
      </div>
    </div>

    <div class="kpi" style="--bar-color: var(--pod)">
      <div>
        <div class="kpi-head">
          <span class="kpi-label">🎧 Podcast (OP3 全平台)</span>
          <span class="badge ${pod.ok ? 'badge-ok' : 'badge-warn'}">${pod.ok ? '已索引 ' + pod.indexed_episodes + ' 集' : '異常'}</span>
        </div>
        ${pod.ok ? `
          <div class="kpi-main">${fmt(pod.total_downloads)} <span style="font-size:0.9rem;color:var(--muted);font-weight:500;">OP3 下載</span></div>
          <div class="kpi-sub">跨 Spotify / Apple / KKBOX / 網頁版<br/>點下方連結看各家官方完播率</div>
        ` : `<div class="err">${esc(pod.error)}</div>`}
      </div>
      <div class="kpi-links">
        ${pod.links ? `
          <a class="chip" href="${esc(pod.links.op3)}" target="_blank">OP3 儀表板 ↗</a>
          <a class="chip" href="${esc(pod.links.spotify_studio)}" target="_blank">Spotify 後台 ↗</a>
          <a class="chip" href="${esc(pod.links.apple_studio)}" target="_blank">Apple 後台 ↗</a>
          <a class="chip" href="${esc(pod.links.kkbox_studio)}" target="_blank">KKBOX 後台 ↗</a>
        ` : ''}
      </div>
    </div>

    <div class="kpi" style="--bar-color: var(--th)">
      <div>
        <div class="kpi-head">
          <span class="kpi-label">🧵 Threads</span>
          <span class="badge ${th.ok ? 'badge-ok' : 'badge-warn'}">${th.ok ? '@' + esc(th.username) : '未設定'}</span>
        </div>
        ${th.ok ? `
          <div class="kpi-main">${fmt(th.total_post_views)} <span style="font-size:0.9rem;color:var(--muted);font-weight:500;">近期貼文瀏覽</span></div>
          <div class="kpi-sub">追蹤 <b>${fmt(th.followers)}</b>・近期 <b>${fmt(th.post_count)}</b> 篇<br/>按讚 ${fmt(th.total_likes)}・回覆 ${fmt(th.total_replies)}</div>
        ` : `<div class="err">${esc(th.error)}</div>`}
      </div>
      <div class="kpi-links">
        ${th.profile_url ? `<a class="chip" href="${esc(th.profile_url)}" target="_blank">Threads 首頁 ↗</a>` : ''}
      </div>
    </div>

    <div class="kpi" style="--bar-color: var(--ig)">
      <div>
        <div class="kpi-head">
          <span class="kpi-label">📸 Instagram Reels</span>
          <span class="badge ${ig.ok ? 'badge-ok' : 'badge-warn'}">${ig.ok ? '@' + esc(ig.username) : '未設定'}</span>
        </div>
        ${ig.ok ? `
          <div class="kpi-main">${fmt(ig.followers)} <span style="font-size:0.9rem;color:var(--muted);font-weight:500;">追蹤者</span></div>
          <div class="kpi-sub">已發佈 <b>${fmt(ig.media_count)}</b> 支內容<br/>單支播放數請看 Business Suite</div>
        ` : `<div class="err">${esc(ig.error)}</div>`}
      </div>
      <div class="kpi-links">
        ${ig.profile_url ? `<a class="chip" href="${esc(ig.profile_url)}" target="_blank">IG 首頁 ↗</a>` : ''}
        ${ig.studio_url ? `<a class="chip" href="${esc(ig.studio_url)}" target="_blank">Business Suite ↗</a>` : ''}
      </div>
    </div>

    <div class="kpi" style="--bar-color: var(--fb)">
      <div>
        <div class="kpi-head">
          <span class="kpi-label">📘 Facebook 粉專</span>
          <span class="badge ${fb.ok ? 'badge-ok' : 'badge-warn'}">${fb.ok ? '自動同步中' : '未設定'}</span>
        </div>
        ${fb.ok ? `
          <div class="kpi-main">${fmt(fb.followers)} <span style="font-size:0.9rem;color:var(--muted);font-weight:500;">追蹤者</span></div>
          <div class="kpi-sub">按讚粉絲 <b>${fmt(fb.fans)}</b>・近期 Reels <b>${fmt(fb.reel_count)}</b> 支<br/>單支播放數請看 Business Suite</div>
        ` : `<div class="err">${esc(fb.error)}</div>`}
      </div>
      <div class="kpi-links">
        ${fb.page_url ? `<a class="chip" href="${esc(fb.page_url)}" target="_blank">FB 粉專 ↗</a>` : ''}
        ${fb.studio_url ? `<a class="chip" href="${esc(fb.studio_url)}" target="_blank">洞察報告 ↗</a>` : ''}
      </div>
    </div>
  </div>`;
}

function renderYouTubeSection(yt) {
  if (!yt || !yt.ok) {
    return `<div class="section"><div class="section-head"><h2>▶ YouTube 近期影片表現</h2></div><div class="err">${esc(yt?.error || '無法載入')}</div></div>`;
  }
  const filtered = (yt.videos || []).filter(v => YT_FILTER === 'ALL' || v.kind === YT_FILTER);
  const rows = filtered.map(v => `
    <tr>
      <td><span class="${v.kind === 'SHORT' ? 'tag-short' : 'tag-long'}">${v.kind === 'SHORT' ? 'Shorts' : '長片'}</span></td>
      <td style="white-space:nowrap;color:var(--muted);">${esc(v.published)}</td>
      <td>
        <div class="title-cell">
          ${v.thumb ? `<img class="thumb" src="${esc(v.thumb)}" alt="" loading="lazy" />` : ''}
          <a class="link" href="${esc(v.url)}" target="_blank">${esc(v.title)}</a>
        </div>
      </td>
      <td class="num" style="color:var(--muted);">${esc(v.duration)}</td>
      <td class="num"><b>${fmt(v.views)}</b></td>
      <td class="num">${fmt(v.likes)}</td>
      <td class="num">${fmt(v.comments)}</td>
      <td class="num" style="color:${v.like_rate >= 3 ? '#4ade80' : 'var(--muted)'};">${v.like_rate.toFixed(1)}%</td>
    </tr>
  `).join('');

  return `<div class="section">
    <div class="section-head">
      <h2>▶ YouTube 近期影片表現（最近 ${filtered.length} 支）</h2>
      <div class="tabs">
        <button class="tab ${YT_FILTER==='ALL'?'active':''}" onclick="setYtFilter('ALL')">全部 (${yt.videos.length})</button>
        <button class="tab ${YT_FILTER==='LONG'?'active':''}" onclick="setYtFilter('LONG')">長片 (${yt.recent_long_count})</button>
        <button class="tab ${YT_FILTER==='SHORT'?'active':''}" onclick="setYtFilter('SHORT')">Shorts (${yt.recent_short_count})</button>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>類型</th><th>發佈時間</th><th>標題</th><th class="num">時長</th><th class="num">觀看</th><th class="num">按讚</th><th class="num">留言</th><th class="num">讚閱比</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="8" style="color:var(--muted);text-align:center;">尚無資料</td></tr>'}</tbody>
      </table>
    </div>
  </div>`;
}

function renderThreadsSection(th) {
  if (!th || !th.ok) {
    return `<div class="section"><div class="section-head"><h2>🧵 Threads 近期早報表現</h2></div><div class="err">${esc(th?.error || '無法載入')}</div></div>`;
  }
  const maxV = Math.max(1, ...(th.posts || []).map(p => p.views));
  const rows = (th.posts || []).map(p => {
    const pct = Math.round((p.views / maxV) * 100);
    return `<tr>
      <td style="white-space:nowrap;color:var(--muted);">${esc(p.published)}</td>
      <td><a class="link" href="${esc(p.url)}" target="_blank">${esc(p.title)}</a></td>
      <td class="num"><span class="bar-bg"><span class="bar-fill" style="width:${pct}%"></span></span><b>${fmt(p.views)}</b></td>
      <td class="num">${fmt(p.likes)}</td>
      <td class="num">${fmt(p.replies)}</td>
      <td class="num">${fmt(p.reposts)}</td>
    </tr>`;
  }).join('');

  return `<div class="section">
    <div class="section-head">
      <h2>🧵 Threads 近期文字早報</h2>
      <a class="btn" href="${esc(th.profile_url)}" target="_blank">開啟 @${esc(th.username)} ↗</a>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>發佈時間</th><th>早報內容</th><th class="num">瀏覽數</th><th class="num">按讚</th><th class="num">回覆</th><th class="num">轉發</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="6" style="color:var(--muted);text-align:center;">尚無貼文</td></tr>'}</tbody>
      </table>
    </div>
  </div>`;
}

function renderPodcastSection(pod) {
  const links = pod?.links || {};
  const eps = (pod?.episodes || []).slice(0, 8);
  const rows = eps.map(e => `
    <tr>
      <td style="white-space:nowrap;color:var(--muted);">${esc(e.published || '—')}</td>
      <td>${esc(e.title.slice(0, 72))}${e.title.length > 72 ? '…' : ''}</td>
      <td class="num"><b>${fmt(e.downloads)}</b></td>
    </tr>
  `).join('');

  const appsHtml = (pod?.app_breakdown || []).length
    ? `<div class="note">平台分布：${pod.app_breakdown.map(a => `<b>${esc(a.name)}</b> ${fmt(a.downloads)}`).join(' ・ ')}</div>`
    : `<div class="note">OP3 會自動統計所有透過 RSS（Spotify / Apple / KKBOX / 網頁版）產生的真實下載；若剛切換前綴或尚未有新下載，數字會先顯示 0。詳細圖表請點右側 OP3 儀表板。</div>`;

  return `<div class="section">
    <div class="section-head">
      <h2>🎧 Podcast 各集狀態（Spotify・Apple・KKBOX・官網）</h2>
      <div class="actions">
        ${links.web ? `<a class="chip" href="${esc(links.web)}" target="_blank">🌐 官網收聽頁</a>` : ''}
        ${links.spotify ? `<a class="chip" href="${esc(links.spotify)}" target="_blank">🟢 Spotify</a>` : ''}
        ${links.apple ? `<a class="chip" href="${esc(links.apple)}" target="_blank">🟣 Apple</a>` : ''}
        ${links.kkbox ? `<a class="chip" href="${esc(links.kkbox)}" target="_blank">🔵 KKBOX</a>` : ''}
        ${links.op3 ? `<a class="btn" href="${esc(links.op3)}" target="_blank">開啟 OP3 完整報表 ↗</a>` : ''}
      </div>
    </div>
    ${appsHtml}
    <div class="table-wrap">
      <table>
        <thead><tr><th>發佈時間</th><th>集數標題</th><th class="num">OP3 下載數</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="3" style="color:var(--muted);text-align:center;">尚無資料</td></tr>'}</tbody>
      </table>
    </div>
  </div>`;
}

function renderSocialReelsSections(ig, fb) {
  const igRows = (ig?.items || []).map(it => `
    <tr>
      <td style="white-space:nowrap;color:var(--muted);">${esc(it.published)}</td>
      <td><a class="link" href="${esc(it.url)}" target="_blank">${esc(it.title)}</a></td>
      <td class="num">${fmt(it.likes)}</td>
      <td class="num">${fmt(it.comments)}</td>
    </tr>
  `).join('');

  const fbRows = (fb?.items || []).map(it => `
    <tr>
      <td style="white-space:nowrap;color:var(--muted);">${esc(it.published)}</td>
      <td><a class="link" href="${esc(it.url)}" target="_blank">${esc(it.title)}</a></td>
    </tr>
  `).join('');

  return `<div class="two-col">
    <div class="section">
      <div class="section-head">
        <h2>📸 Instagram Reels 同步紀錄</h2>
        ${ig?.studio_url ? `<a class="btn" href="${esc(ig.studio_url)}" target="_blank">看播放數 (Business Suite) ↗</a>` : ''}
      </div>
      ${ig?.insights_note ? `<div class="note">${esc(ig.insights_note)}</div>` : ''}
      <div class="table-wrap">
        <table>
          <thead><tr><th>發佈時間</th><th>標題</th><th class="num">讚</th><th class="num">留言</th></tr></thead>
          <tbody>${igRows || '<tr><td colspan="4" style="color:var(--muted);text-align:center;">尚無紀錄</td></tr>'}</tbody>
        </table>
      </div>
    </div>

    <div class="section">
      <div class="section-head">
        <h2>📘 Facebook 粉專 Reels 同步紀錄</h2>
        ${fb?.studio_url ? `<a class="btn" href="${esc(fb.studio_url)}" target="_blank">看播放數 (Business Suite) ↗</a>` : ''}
      </div>
      ${fb?.insights_note ? `<div class="note">${esc(fb.insights_note)}</div>` : ''}
      <div class="table-wrap">
        <table>
          <thead><tr><th>發佈時間</th><th>標題</th></tr></thead>
          <tbody>${fbRows || '<tr><td colspan="2" style="color:var(--muted);text-align:center;">尚無紀錄</td></tr>'}</tbody>
        </table>
      </div>
    </div>
  </div>`;
}

function renderAll() {
  if (!STATE) return;
  document.getElementById('updatedAt').textContent = '最後更新：' + STATE.updated_at;
  document.getElementById('app').innerHTML =
    renderKPIs(STATE) +
    renderYouTubeSection(STATE.youtube) +
    renderThreadsSection(STATE.threads) +
    renderPodcastSection(STATE.podcast) +
    renderSocialReelsSections(STATE.instagram, STATE.facebook);
}

function setYtFilter(f) {
  YT_FILTER = f;
  renderAll();
}

async function loadData(force = false) {
  const btn = document.getElementById('refreshBtn');
  btn.disabled = true;
  btn.textContent = '⏳ 同步中...';
  try {
    const res = await fetch('/api/stats' + (force ? '?force=1' : ''));
    STATE = await res.json();
    renderAll();
  } catch (err) {
    document.getElementById('app').innerHTML = `<div class="section"><div class="err">載入失敗：${esc(err)}</div></div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = '🔄 立即更新';
  }
}

function setupAutoRefresh() {
  if (AUTO_TIMER) clearInterval(AUTO_TIMER);
  const cb = document.getElementById('autoRefresh');
  if (cb && cb.checked) {
    AUTO_TIMER = setInterval(() => loadData(true), 5 * 60 * 1000);
  }
}

document.getElementById('autoRefresh').addEventListener('change', setupAutoRefresh);
loadData(false);
setupAutoRefresh();
</script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return  # Keep terminal clean

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", DASHBOARD_HTML.encode("utf-8"))
        elif parsed.path == "/api/stats":
            qs = urllib.parse.parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            data = collect_all_stats(force=force)
            self._send(200, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))
        else:
            self._send(404, "text/plain; charset=utf-8", b"Not Found")


def _get_lan_ip() -> str:
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main() -> None:
    parser = argparse.ArgumentParser(description="早安咖啡聊世界 — 全平台媒體監看儀表板")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0 for LAN access)")
    parser.add_argument("--port", type=int, default=8787, help="Local port (default: 8787)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    local_url = f"http://127.0.0.1:{args.port}"
    lan_ip = _get_lan_ip()
    lan_url = f"http://{lan_ip}:{args.port}"
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"[dashboard] ☕ 早安咖啡聊世界 全平台監看中心已啟動：", flush=True)
    print(f"[dashboard]   本機：{local_url}", flush=True)
    if args.host == "0.0.0.0" and lan_ip != "127.0.0.1":
        print(f"[dashboard]   區網（Mac / 手機同 Wi-Fi）：{lan_url}", flush=True)
    print("[dashboard] 按 Ctrl+C 關閉伺服器。", flush=True)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(local_url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] 已關閉監看伺服器。", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
