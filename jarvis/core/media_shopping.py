"""Music Playback (Local Files + Spotify + YouTube) & Safe Multi-Store Shopping Assistant (Amazon, Flipkart, Meesho, Myntra)."""

from __future__ import annotations

import os
import re
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus


AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".wma"}

MUSIC_PLAYERS: dict[str, dict[str, str]] = {
    "spotify": {"name": "Spotify", "url": "https://open.spotify.com/search/{q}", "home": "https://open.spotify.com/"},
    "youtube": {"name": "YouTube", "url": "https://www.youtube.com/results?search_query={q}", "home": "https://www.youtube.com/"},
    "youtube music": {"name": "YouTube Music", "url": "https://music.youtube.com/search?q={q}", "home": "https://music.youtube.com/"},
    "yt music": {"name": "YouTube Music", "url": "https://music.youtube.com/search?q={q}", "home": "https://music.youtube.com/"},
    "apple music": {"name": "Apple Music", "url": "https://music.apple.com/search?term={q}", "home": "https://music.apple.com/"},
    "jiosaavn": {"name": "JioSaavn", "url": "https://www.jiosaavn.com/search/{q}", "home": "https://www.jiosaavn.com/"},
    "saavn": {"name": "JioSaavn", "url": "https://www.jiosaavn.com/search/{q}", "home": "https://www.jiosaavn.com/"},
    "gaana": {"name": "Gaana", "url": "https://gaana.com/search/{q}", "home": "https://gaana.com/"},
    "wynk": {"name": "Wynk Music", "url": "https://wynk.in/music/detailsearch/{q}", "home": "https://wynk.in/music"},
    "wynk music": {"name": "Wynk Music", "url": "https://wynk.in/music/detailsearch/{q}", "home": "https://wynk.in/music"},
    "amazon music": {"name": "Amazon Music", "url": "https://music.amazon.in/search/{q}", "home": "https://music.amazon.in/"},
    "soundcloud": {"name": "SoundCloud", "url": "https://soundcloud.com/search?q={q}", "home": "https://soundcloud.com/"},
    "tidal": {"name": "Tidal", "url": "https://listen.tidal.com/search?q={q}", "home": "https://listen.tidal.com/"},
    "deezer": {"name": "Deezer", "url": "https://www.deezer.com/search/{q}", "home": "https://www.deezer.com/"},
    "bandcamp": {"name": "Bandcamp", "url": "https://bandcamp.com/search?q={q}", "home": "https://bandcamp.com/"},
    "hungama": {"name": "Hungama Music", "url": "https://www.hungama.com/search/{q}", "home": "https://www.hungama.com/"},
    "pandora": {"name": "Pandora", "url": "https://www.pandora.com/search/{q}/all", "home": "https://www.pandora.com/"},
}


PAYMENT_METHODS: dict[str, str] = {
    "upi": "UPI (GPay / PhonePe / Paytm)",
    "gpay": "UPI (Google Pay)",
    "google pay": "UPI (Google Pay)",
    "phonepe": "UPI (PhonePe)",
    "paytm": "UPI / Paytm Wallet",
    "card": "Credit / Debit Card",
    "credit card": "Credit Card",
    "debit card": "Debit Card",
    "netbanking": "Net Banking",
    "net banking": "Net Banking",
    "cod": "Cash on Delivery (COD)",
    "cash on delivery": "Cash on Delivery (COD)",
    "cash": "Cash on Delivery (COD)",
    "emi": "EMI / Pay Later",
    "wallet": "Digital Wallet",
}

SHOPPING_STORES: dict[str, dict[str, str]] = {
    "amazon": {
        "name": "Amazon India",
        "search_url": "https://www.amazon.in/s?k={query}",
        "checkout_url": "https://www.amazon.in/gp/cart/view.html",
    },
    "flipkart": {
        "name": "Flipkart",
        "search_url": "https://www.flipkart.com/search?q={query}",
        "checkout_url": "https://www.flipkart.com/viewcart",
    },
    "meesho": {
        "name": "Meesho",
        "search_url": "https://www.meesho.com/search?q={query}",
        "checkout_url": "https://www.meesho.com/checkout",
    },
    "myntra": {
        "name": "Myntra",
        "search_url": "https://www.myntra.com/{slug}",
        "checkout_url": "https://www.myntra.com/checkout/cart",
    },
}


@dataclass
class MusicResult:
    ok: bool
    message: str
    source: str = ""
    track_path: str = ""
    url: str = ""
    stream_url: str = ""
    title: str = ""


@dataclass
class PendingOrder:
    store_key: str
    store_name: str
    item: str
    search_url: str
    checkout_url: str
    payment_method: str = ""


@dataclass
class ShoppingResult:
    ok: bool
    message: str
    awaiting_payment_method: bool = False
    redirected_url: str = ""
    pending_order: Optional[PendingOrder] = None


class MusicController:
    """Plays local audio files (Windows MCI / default player) as well as Spotify and YouTube."""

    def __init__(self, search_roots: Optional[list[Path]] = None) -> None:
        self._roots = search_roots or [
            Path.home() / "Music",
            Path.home() / "Downloads",
            Path.home() / "Desktop",
            Path.home() / "Documents",
            Path.home() / "OneDrive" / "Music",
            Path.home() / "OneDrive" / "Downloads",
        ]
        self._lock = threading.Lock()
        self._playing_alias: str = ""
        self._current_track: str = ""
        self._stream_active: bool = False
        self._stop_flag = threading.Event()

    def find_local_tracks(self, query: str = "", max_depth: int = 3) -> list[Path]:
        q_tokens = [t for t in re.split(r"\s+", (query or "").lower().strip()) if len(t) >= 2]
        matches: list[tuple[int, Path]] = []
        seen: set[Path] = set()

        for root in self._roots:
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                rel_parts = Path(dirpath).relative_to(root).parts
                if len(rel_parts) >= max_depth:
                    dirnames[:] = []
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", ".git")]
                for fn in filenames:
                    p = Path(dirpath) / fn
                    if p.suffix.lower() not in AUDIO_EXTENSIONS or p in seen:
                        continue
                    seen.add(p)
                    name_low = p.stem.lower()
                    if not q_tokens:
                        matches.append((1, p))
                    else:
                        score = sum(1 for tok in q_tokens if tok in name_low)
                        if score > 0:
                            matches.append((score, p))
                    if len(matches) >= 50:
                        break
        matches.sort(key=lambda item: (-item[0], item[1].name.lower()))
        return [p for _s, p in matches]

    def stop_local(self) -> MusicResult:
        self._stop_flag.set()
        if os.name == "nt" and self._playing_alias:
            try:
                import ctypes
                winmm = ctypes.windll.winmm
                winmm.mciSendStringW(f"stop {self._playing_alias}", None, 0, None)
                winmm.mciSendStringW(f"close {self._playing_alias}", None, 0, None)
            except Exception:
                pass
        was_stream = self._stream_active
        prev = self._current_track
        self._playing_alias = ""
        self._current_track = ""
        self._stream_active = False
        return MusicResult(
            ok=True,
            message=f"Stopped music playback{f' ({prev})' if prev else ''}, sir.",
            source="in_app_stream" if was_stream else "local",
        )

    def pause_local(self) -> MusicResult:
        if os.name == "nt" and self._playing_alias:
            try:
                import ctypes
                ctypes.windll.winmm.mciSendStringW(f"pause {self._playing_alias}", None, 0, None)
                return MusicResult(ok=True, message=f"Paused '{self._current_track}', sir.", source="local")
            except Exception:
                pass
        if self._stream_active:
            return MusicResult(ok=True, message=f"Paused '{self._current_track or 'music'}', sir.", source="in_app_stream")
        return MusicResult(ok=False, message="No audio track is currently playing in J.A.R.V.I.S.", source="local")

    def resume_local(self) -> MusicResult:
        if os.name == "nt" and self._playing_alias:
            try:
                import ctypes
                ctypes.windll.winmm.mciSendStringW(f"resume {self._playing_alias}", None, 0, None)
                return MusicResult(ok=True, message=f"Resumed '{self._current_track}', sir.", source="local")
            except Exception:
                pass
        if self._stream_active:
            return MusicResult(ok=True, message=f"Resumed '{self._current_track or 'music'}', sir.", source="in_app_stream")
        return MusicResult(ok=False, message="No paused audio track to resume, sir.", source="local")

    def _play_file_background(self, track: Path) -> None:
        self.stop_local()
        self._stop_flag.clear()
        self._current_track = track.name
        if os.name != "nt":
            return

        def _worker() -> None:
            import ctypes
            winmm = ctypes.windll.winmm
            alias = f"jarvis_music_{int(time.time() * 1000) % 100000}"
            self._playing_alias = alias
            mci_type = "waveaudio" if track.suffix.lower() == ".wav" else "mpegvideo"
            buf = ctypes.create_unicode_buffer(128)
            rc = winmm.mciSendStringW(f'open "{track}" type {mci_type} alias {alias}', None, 0, None)
            if rc != 0:
                try:
                    os.startfile(str(track))  # type: ignore[attr-defined]
                except Exception:
                    pass
                return
            winmm.mciSendStringW(f"play {alias}", None, 0, None)
            try:
                while not self._stop_flag.is_set():
                    winmm.mciSendStringW(f"status {alias} mode", buf, 128, None)
                    if buf.value.lower() not in ("playing", "paused"):
                        break
                    time.sleep(0.25)
            finally:
                winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
                if self._playing_alias == alias:
                    self._playing_alias = ""

        threading.Thread(target=_worker, daemon=True).start()

    def play_local(self, query: str = "", launch_player: bool = True) -> MusicResult:
        tracks = self.find_local_tracks(query)
        if not tracks:
            return MusicResult(
                ok=False,
                message=(
                    f"No matching audio files found for '{query}' in your Music/Downloads/Desktop folders, sir."
                    if query
                    else "No audio files (.mp3/.wav/.flac/.m4a) found in your Music or Downloads folder, sir."
                ),
                source="local",
            )
        chosen = tracks[0]
        if launch_player:
            self._play_file_background(chosen)
        return MusicResult(
            ok=True,
            message=f"Playing '{chosen.name}' from your files, sir.",
            source="local",
            track_path=str(chosen),
        )

    def play_spotify(self, query: str = "", open_browser: bool = True) -> MusicResult:
        q = (query or "").strip()
        if q:
            url = f"https://open.spotify.com/search/{quote_plus(q)}"
            msg = f"Opening Spotify to play '{q}', sir."
        else:
            url = "https://open.spotify.com/"
            msg = "Opening Spotify, sir."
        if open_browser:
            webbrowser.open(url)
        return MusicResult(ok=True, message=msg, source="spotify", url=url)


    def play_on_player(self, player_name: str, query: str = "", open_browser: bool = True, launch_local: bool = True) -> MusicResult:
        """Play music on ANY web streaming service, desktop media player (VLC/WMP/Groove/Foobar/AIMP), or local files."""
        p_low = (player_name or "").strip().lower()
        q = (query or "").strip()

        # 1. Local PC files ("files", "folder", "pc", "laptop", "computer", "local")
        if any(k in p_low for k in ("file", "folder", "local", "pc", "laptop", "computer", "downloads", "music folder")):
            return self.play_local(q, launch_player=launch_local)

        # 2. Known web music players (Apple Music, JioSaavn, Gaana, Wynk, Amazon Music, SoundCloud, Spotify, YouTube, Tidal, Deezer, etc.)
        for key in sorted(MUSIC_PLAYERS.keys(), key=len, reverse=True):
            if key in p_low:
                meta = MUSIC_PLAYERS[key]
                url = meta["url"].format(q=quote_plus(q)) if q else meta["home"]
                if open_browser:
                    webbrowser.open(url)
                msg = f"Opening {meta['name']} to play '{q}', sir." if q else f"Opening {meta['name']}, sir."
                return MusicResult(ok=True, message=msg, source=key, url=url)

        # 3. Desktop media players (VLC, Windows Media Player, Media Player, Foobar2000, AIMP, iTunes) + optional local track
        tracks = self.find_local_tracks(q) if q else []
        if os.name == "nt":
            import shutil, subprocess
            desktop_bins = {
                "vlc": [r"C:\Program Files\VideoLAN\VLC\vlc.exe", r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe"],
                "foobar": [r"C:\Program Files\foobar2000\foobar2000.exe", r"C:\Program Files (x86)\foobar2000\foobar2000.exe"],
                "aimp": [r"C:\Program Files (x86)\AIMP\AIMP.exe", r"C:\Program Files\AIMP\AIMP.exe"],
                "windows media player": [r"C:\Program Files\Windows Media Player\wmplayer.exe", r"C:\Program Files (x86)\Windows Media Player\wmplayer.exe"],
                "wmp": [r"C:\Program Files\Windows Media Player\wmplayer.exe"],
                "itunes": [r"C:\Program Files\iTunes\iTunes.exe"],
            }
            for bin_key, paths in desktop_bins.items():
                if bin_key in p_low:
                    exe = next((p for p in paths if os.path.exists(p)), None) or shutil.which(bin_key.split()[0])
                    if exe:
                        args = [exe, str(tracks[0])] if tracks else [exe]
                        subprocess.Popen(args)
                        return MusicResult(
                            ok=True,
                            message=f"Launched {player_name.strip()} {f'playing {tracks[0].name}' if tracks else ''}, sir.".strip(),
                            source=bin_key,
                            track_path=str(tracks[0]) if tracks else "",
                        )

        # 4. If a local track matches, play it; otherwise open web search for the requested player
        if tracks:
            return self.play_local(q, launch_player=launch_local)
        clean_player = re.sub(r"[^a-zA-Z0-9]+", "", p_low) or "music"
        url = f"https://www.google.com/search?q={quote_plus(f'{player_name} {q}'.strip())}"
        if open_browser:
            webbrowser.open(url)
        return MusicResult(
            ok=True,
            message=f"Opening {player_name.strip() or clean_player} to play '{q or 'music'}', sir.",
            source=p_low or "music",
            url=url,
        )

    @staticmethod
    def _resolve_youtube_watch_url(query: str) -> Optional[str]:
        """Resolve the top YouTube video ID so the song autoplays directly instead of opening a search page."""
        q = (query or "").strip()
        if not q:
            return None
        try:
            import urllib.request

            search_url = f"https://www.youtube.com/results?search_query={quote_plus(q + ' song')}"
            req = urllib.request.Request(
                search_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                html = resp.read(512_000).decode("utf-8", errors="replace")
            m = re.search(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"', html)
            if m:
                vid = m.group(1)
                return f"https://www.youtube.com/watch?v={vid}&autoplay=1"
        except Exception:
            pass
        return None

    @staticmethod
    def _music_cache_dir() -> Path:
        import tempfile
        cache_dir = Path(tempfile.gettempdir()) / "jarvis_music_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    @classmethod
    def _prune_music_cache(cls, cache_dir: Path, keep_latest: int = 30) -> None:
        try:
            files = sorted(
                (p for p in cache_dir.iterdir() if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in files[keep_latest:]:
                try:
                    old.unlink()
                except Exception:
                    pass
        except Exception:
            pass

    @classmethod
    def _download_audio_ytdlp(cls, query: str) -> tuple[Optional[dict[str, str]], str]:
        """Fetch audio via yt-dlp into a local cache file so QMediaPlayer / Windows audio never hits HTTP 403 Forbidden."""
        q = (query or "").strip()
        if not q:
            return None, "empty"
        try:
            import yt_dlp  # type: ignore
        except ImportError:
            return None, "missing_ytdlp"

        cache_dir = cls._music_cache_dir()
        safe_slug = re.sub(r"[^a-z0-9]+", "_", q.lower()).strip("_")[:60] or "track"
        # Reuse cached file if already downloaded recently
        for ext in (".m4a", ".mp3", ".webm", ".opus", ".aac", ".ogg"):
            cached = sorted(cache_dir.glob(f"{safe_slug}__*{ext}"))
            if cached and cached[0].stat().st_size > 10_000:
                title = cached[0].stem.split("__", 1)[1].replace("_", " ") if "__" in cached[0].stem else q
                return {"local_path": str(cached[0]), "title": title, "webpage_url": ""}, "ok"

        outtmpl = str(cache_dir / f"{safe_slug}__%(title).60B.%(ext)s")
        ydl_opts = {
            "format": "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best",
            "outtmpl": outtmpl,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "default_search": "ytsearch1",
            "socket_timeout": 15,
            "retries": 2,
            "extractor_args": {"youtube": {"player_client": ["android", "web"]}},
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"ytsearch1:{q} song", download=True)
                if not isinstance(info, dict):
                    return None, "no_results"
                entries = info.get("entries")
                entry = entries[0] if isinstance(entries, list) and entries else info
                if not isinstance(entry, dict):
                    return None, "no_results"
                downloaded = ""
                req_dl = entry.get("requested_downloads") or []
                if isinstance(req_dl, list) and req_dl and isinstance(req_dl[0], dict):
                    downloaded = str(req_dl[0].get("filepath") or "").strip()
                if not downloaded:
                    downloaded = str(ydl.prepare_filename(entry) or "").strip()
                dl_path = Path(downloaded) if downloaded else None
                if not dl_path or not dl_path.exists():
                    candidates = sorted(cache_dir.glob(f"{safe_slug}__*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
                    dl_path = candidates[0] if candidates else None
                if not dl_path or not dl_path.exists() or dl_path.stat().st_size == 0:
                    return None, "download_failed"
                cls._prune_music_cache(cache_dir)
                return (
                    {
                        "local_path": str(dl_path),
                        "title": str(entry.get("title") or q).strip(),
                        "webpage_url": str(entry.get("webpage_url") or "").strip(),
                    },
                    "ok",
                )
        except Exception as exc:
            return None, f"error:{exc}"

    def play_song(self, query: str, open_browser: bool = False, launch_local: bool = True) -> MusicResult:
        """Play any requested song directly inside J.A.R.V.I.S. (local audio first, then yt-dlp cached local audio — zero browser redirect & zero HTTP 403)."""
        q = re.sub(r"\s+(?:song|track|audio|music)$", "", (query or "").strip(), flags=re.IGNORECASE).strip()
        tracks = self.find_local_tracks(q) if q else []
        if tracks:
            chosen = tracks[0]
            self._stream_active = False
            if launch_local:
                self._play_file_background(chosen)
            return MusicResult(
                ok=True,
                message=f"Playing '{chosen.name}' directly inside J.A.R.V.I.S., sir.",
                source="local",
                track_path=str(chosen),
                title=chosen.stem,
            )

        audio_info, reason = self._download_audio_ytdlp(q)
        if audio_info and audio_info.get("local_path"):
            self.stop_local()
            title = audio_info.get("title") or q
            local_path = audio_info["local_path"]
            self._stream_active = True
            self._current_track = title
            return MusicResult(
                ok=True,
                message=f"Playing '{title}' directly inside J.A.R.V.I.S., sir.",
                source="in_app_stream",
                track_path=local_path,
                stream_url=local_path,
                title=title,
                url=audio_info.get("webpage_url", ""),
            )

        if reason == "missing_ytdlp":
            return MusicResult(
                ok=False,
                message=(
                    f"I couldn't find '{q}' in your local Music/Downloads folders, and in-app audio playback requires 'yt-dlp', sir. "
                    "Please re-run setup_windows11.bat (or run '.venv\\Scripts\\python.exe -m pip install yt-dlp') so I can play any song directly inside J.A.R.V.I.S. without opening YouTube."
                ),
                source="ytdlp_missing",
            )

        return MusicResult(
            ok=False,
            message=(
                f"I couldn't play '{q}' directly inside J.A.R.V.I.S. right now, sir (check your internet connection or try a slightly different song name). "
                f"Say 'play {q} on youtube' if you want me to open it in your browser instead."
            ),
            source="stream_error",
        )

    def play_youtube(self, query: str = "", youtube_music: bool = False, open_browser: bool = True) -> MusicResult:
        q = (query or "").strip()
        if youtube_music:
            url = f"https://music.youtube.com/search?q={quote_plus(q)}" if q else "https://music.youtube.com/"
            label = "YouTube Music"
        else:
            watch_url = self._resolve_youtube_watch_url(q) if q else None
            url = watch_url or (f"https://www.youtube.com/results?search_query={quote_plus(q)}" if q else "https://www.youtube.com/")
            label = "YouTube"
        msg = f"Playing '{q}' on {label}, sir." if q else f"Opening {label}, sir."
        if open_browser:
            webbrowser.open(url)
        return MusicResult(ok=True, message=msg, source="youtube", url=url)


class ShoppingAssistant:
    """Safe multi-platform shopping assistant (Amazon, Flipkart, Meesho, Myntra).

    Never completes financial transactions autonomously:
    1. Searches/prepares the product on the chosen store
    2. Explicitly asks the user which payment method they want (UPI, Card, Net Banking, COD)
    3. Alerts the user and redirects to the store page at the final payment step for safe user checkout
    """

    def __init__(self, open_browser: bool = True) -> None:
        self.open_browser = open_browser
        self.pending_order: Optional[PendingOrder] = None

    @staticmethod
    def resolve_store(text: str) -> Optional[str]:
        low = (text or "").lower()
        for key in ("amazon", "flipkart", "meesho", "myntra"):
            if re.search(rf"\b{key}\b", low):
                return key
        return None

    @staticmethod
    def resolve_payment_method(text: str) -> Optional[str]:
        low = (text or "").lower().strip()
        for alias in sorted(PAYMENT_METHODS.keys(), key=len, reverse=True):
            if re.search(rf"\b{re.escape(alias)}\b", low):
                return PAYMENT_METHODS[alias]
        return None

    def start_purchase(self, item: str, store_key: str) -> ShoppingResult:
        store = SHOPPING_STORES.get(store_key)
        if store is None:
            return ShoppingResult(
                ok=False,
                message="Please specify Amazon, Flipkart, Meesho, or Myntra, sir.",
            )
        clean_item = (item or "").strip(" .?!")
        if not clean_item:
            return ShoppingResult(ok=False, message=f"What would you like to buy on {store['name']}, sir?")

        slug = re.sub(r"[^a-zA-Z0-9]+", "-", clean_item.lower()).strip("-") or "products"
        search_url = store["search_url"].format(query=quote_plus(clean_item), slug=slug)
        order = PendingOrder(
            store_key=store_key,
            store_name=store["name"],
            item=clean_item,
            search_url=search_url,
            checkout_url=store["checkout_url"],
        )
        self.pending_order = order

        if self.open_browser:
            webbrowser.open(search_url)

        return ShoppingResult(
            ok=True,
            awaiting_payment_method=True,
            redirected_url=search_url,
            pending_order=order,
            message=(
                f"I've opened '{clean_item}' on {store['name']}, sir. "
                "Before checkout, which payment method would you like to use — "
                "UPI (GPay/PhonePe), Credit/Debit Card, Net Banking, or Cash on Delivery (COD)?"
            ),
        )

    def confirm_payment_and_redirect(self, payment_text: str) -> ShoppingResult:
        if self.pending_order is None:
            return ShoppingResult(ok=False, message="There is no active shopping order waiting for payment, sir.")

        method = self.resolve_payment_method(payment_text)
        if method is None:
            return ShoppingResult(
                ok=False,
                awaiting_payment_method=True,
                pending_order=self.pending_order,
                message=(
                    "Please choose a payment method: UPI (GPay/PhonePe), Credit/Debit Card, "
                    "Net Banking, or Cash on Delivery (COD)."
                ),
            )

        order = self.pending_order
        order.payment_method = method
        target_url = order.checkout_url
        if self.open_browser:
            webbrowser.open(target_url)

        self.pending_order = None
        return ShoppingResult(
            ok=True,
            awaiting_payment_method=False,
            redirected_url=target_url,
            pending_order=order,
            message=(
                f"Payment method set to {method} for '{order.item}' on {order.store_name}. "
                f"Calling you now and redirecting to the {order.store_name} payment/checkout page so you can safely complete the final payment, sir!"
            ),
        )
