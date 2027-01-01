#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import re
import time
from curl_cffi import requests
from typing import List, Dict, Optional, Any
from urllib.parse import quote, urlparse, unquote, urljoin, parse_qsl, urlencode
from bs4 import BeautifulSoup

from .models import is_topcinema_host
from .config import (
    BASE_URL, MIRROR_DOMAINS, DOMAIN_CACHE_FILE, CONFIG_DIR,
    HEADERS, AJAX_HEADERS,
    REQUEST_TIMEOUT,
)

logger = logging.getLogger(__name__)

SEARCH_LIMIT = 30  # The title search never returns more cards than this.


class SiteUnavailable(ConnectionError):
    """No address of the site gave a usable answer."""



def clean_text(text: str) -> str:
    if not text:
        return ""
    return " ".join(text.strip().split())

def clean_arabic_title(text: str) -> str:
    if not text:
        return text
    
    # Remove catalog wrappers, not the language of the title itself.
    text = re.sub(r'^\s*(?:(?:مشاهدة|تحميل)\s+)?(?:فيلم|مسلسل|انمي|أنمي)\s+', '', text)
    text = re.sub(r'\s+(?:مترجم(?:ة)?|مدبلج(?:ة)?)(?:\s+(?:اون|أون)\s+لاين)?\s*$', '', text)
    
    parts = text.split()
    seen_numbers = set()
    cleaned_parts = []
    for part in parts:
        if part.isdigit():
            if part not in seen_numbers:
                cleaned_parts.append(part)
                seen_numbers.add(part)
        else:
            cleaned_parts.append(part)
    
    text = ' '.join(cleaned_parts)
    
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

def clean_show_title(title: str) -> str:
    if not title:
        return ""
        
    t = title
    
    # 1. Strip season and episode indicators (with Arabic and English prefixes & words) BEFORE stripping Arabic letters
    meta_patterns = [
        # Arabic & English season indicators (e.g. الموسم الرابع, الموسم 4, Season 4, S04)
        r'\b(?:season)\s*\d*\b|\b[sS]\d+\b|\bالموسم\s*(?:الاول|الأول|الثاني|الثالث|الرابع|الخامس|السادس|السابع|الثامن|التاسع|العاشر|\d+)?',
        # Arabic & English episode indicators (e.g. الحلقة 13, الحلقة 1 و 2, Episode 13, Ep 13, E13)
        r'\b(?:episode|ep)\s*\d*\b|\b[eE]\d+\b|\b(?:الحلقة|حلقة)\s*(?:\d+(?:\s*(?:و|-|to|&|and)\s*\d+)*|\bال[^\s]+\b)?',
        # Part indicators (e.g. الجزء الثاني, Part 2)
        r'\b(?:part)\s+\d+\b|\bالجزء\s*(?:الاول|الأول|الثاني|الثالث|الرابع|الخامس|\d+)?',
        # Quality & release tags
        r'\b(?:1080p|720p|480p|360p)\b',
        r'\b(?:WEB-DL|BluRay|HDTV|CAM|WEBRip|HDRip)\b',
        r'\b(?:x264|x265|HEVC)\b',
        r'\b(?:\d{1,2}\.\d)\b',
        r'[★⭐]\s*\d+\.?\d*',
        r'\[\s*\d+\.?\d*\s*\]',
    ]
    for pattern in meta_patterns:
        t = re.sub(pattern, '', t, flags=re.IGNORECASE)
    
    cleaned = clean_arabic_title(t)
    
    if cleaned.lower() == 'topcinema':
        return ""

    cleaned = re.sub(r'\s+', ' ', cleaned).strip(' .-_:')
    return cleaned

def burned_language(title: Optional[str]) -> Optional[str]:
    """Language of the text inside the picture, from the site's own title: 'ar', '' for dubbed, None if not stated."""
    title = str(title or '')
    return 'ar' if 'مترجم' in title else '' if 'مدبلج' in title else None

def collection_name(title: str) -> str:
    """'سلسلة افلام جومانجي Jumanji مترجمة' -> 'Jumanji'; terminals cannot draw the Arabic part well."""
    text = re.sub(r"[\u0600-\u06ff]+", "\n", title or "")
    names = [clean_text(part).strip(" -–:|") for part in text.split("\n")]
    return max((name for name in names if re.search("[A-Za-z]", name)), key=len, default="") or clean_text(title)

def parse_episode_number(ep_str: str) -> float:
    if not ep_str:
        return 99999.0
    
    ep_str = str(ep_str).strip()
    
    if ep_str.lower() == "special" or ep_str == "0":
        return 0.0
    
    match = re.search(r'(\d+(?:\.\d+)?)', ep_str)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            pass
    
    return 99999.0

def extract_season_number(text: str) -> int:
    # URL decode first (handles %d9%85 etc.)
    text = unquote(text)
    text_lower = text.lower()
    
    text_normalized = text_lower.replace('-', ' ').replace('_', ' ')
    
    if 'final' in text_normalized or 'نهائي' in text_normalized or 'الأخير' in text_normalized:
        part_match = re.search(r'(?:part|الجزء|جزء)[- ]?(\d+)', text_normalized)
        if part_match:
            return 100 + int(part_match.group(1))
        return 100
    
    # Arabic ordinals mapping (order matters - check longer phrases first!)
    arabic_ordinals = {
        # Teens (11-19) - must come before basic numbers
        'الحادي عشر': 11, 'حادي عشر': 11,
        'الثاني عشر': 12, 'ثاني عشر': 12,
        'الثالث عشر': 13, 'ثالث عشر': 13,
        'الرابع عشر': 14, 'رابع عشر': 14,
        'الخامس عشر': 15, 'خامس عشر': 15,
        'السادس عشر': 16, 'سادس عشر': 16,
        'السابع عشر': 17, 'سابع عشر': 17,
        'الثامن عشر': 18, 'ثامن عشر': 18,
        'التاسع عشر': 19, 'تاسع عشر': 19,
        'الحادي والعشرون': 21, 'حادي والعشرون': 21,
        'الثاني والعشرون': 22, 'ثاني والعشرون': 22,
        'العشرون': 20, 'عشرون': 20,
        'العاشر': 10, 'عاشر': 10,
        'التاسع': 9, 'تاسع': 9,
        'الثامن': 8, 'ثامن': 8,
        'السابع': 7, 'سابع': 7,
        'السادس': 6, 'سادس': 6,
        'الخامس': 5, 'خامس': 5,
        'الرابع': 4, 'رابع': 4,
        'الثالث': 3, 'ثالث': 3,
        'الثاني': 2, 'ثاني': 2,
        'الاول': 1, 'الأول': 1, 'اول': 1,
    }
    
    for ordinal in sorted(arabic_ordinals.keys(), key=len, reverse=True):
        if ordinal in text_normalized:
            return arabic_ordinals[ordinal]
    
    match = re.search(r'(?:الموسم|season)[- ]?(\d+)|(?:^|/)s(\d+)(?:$|/)', text_normalized)
    if match:
        for group in match.groups():
            if group:
                return int(group)
    
    return 1

def extract_season_part(text: str) -> Optional[str]:
    text = unquote(text).lower().replace('-', ' ').replace('_', ' ')
    
    part_match = re.search(r'(?:part|الجزء|جزء)[- ]?(\d+)|p(\d+)', text, re.IGNORECASE)
    if part_match:
        part_num = part_match.group(1) or part_match.group(2)
        return f"Part {part_num}"
    
    if 'الجزء الثاني' in text or 'part 2' in text or 'cour 2' in text:
        return "Part 2"
    elif 'الجزء الاول' in text or 'الجزء الأول' in text or 'part 1' in text or 'cour 1' in text:
        return "Part 1"
    
    return None

class TopCinemaScraper:
    
    def __init__(self, base_url: Optional[str] = None, auto_discover: bool = True):
        from .processor import VidTubeProcessor
        self.session = requests.Session(impersonate="chrome120")
        
        self.base_url = (base_url or BASE_URL).rstrip('/')
        
        headers = HEADERS.copy()
        headers["Referer"] = self.base_url
        self.session.headers.update(headers)
        self.vidtube_processor = VidTubeProcessor(self.session, referer=self.base_url)
        self._last_failover_at = 0.0
        
        if auto_discover:
            self._discover_domain()
    
    def _set_active_domain(self, domain: str):
        self.base_url = domain.rstrip('/')
        self.session.headers["Referer"] = self.base_url
        if hasattr(self, 'vidtube_processor') and self.vidtube_processor:
            self.vidtube_processor.headers["Referer"] = self.base_url
            self.vidtube_processor.headers["Origin"] = self.base_url

    def _save_domain_cache(self, domain: str):
        try:
            from .atomic import atomic_write_json
            atomic_write_json(DOMAIN_CACHE_FILE, {
                "domain": domain,
                "timestamp": time.time()
            })
        except Exception:
            pass

    @staticmethod
    def _extract_html_redirect(html: str, current_url: str) -> Optional[str]:
        """Extract <meta http-equiv="refresh"> or JS location redirect URLs from HTML."""
        if not html:
            return None
        snippet = html[:15000]
        meta_match = re.search(
            r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\'][^"\']*url=([^"\'>\s]+)',
            snippet,
            re.IGNORECASE,
        )
        if not meta_match:
            meta_match = re.search(
                r'<meta[^>]+content=["\'][^"\']*url=([^"\'>\s]+)["\'][^>]+http-equiv=["\']?refresh["\']?',
                snippet,
                re.IGNORECASE,
            )
        target = meta_match.group(1).strip() if meta_match else None
        if not target:
            js_match = re.search(
                r'(?:window\.)?location(?:\.href)?\s*=\s*["\'](https?://[^"\']+)["\']|'
                r'(?:window\.)?location\.replace\(\s*["\'](https?://[^"\']+)["\']\s*\)',
                snippet,
                re.IGNORECASE,
            )
            if js_match:
                target = (js_match.group(1) or js_match.group(2) or "").strip()
        if not target:
            return None
        resolved = urljoin(current_url, target)
        parsed = urlparse(resolved)
        cur_parsed = urlparse(current_url)
        if parsed.scheme in ("http", "https") and parsed.netloc and parsed.netloc != cur_parsed.netloc:
            return resolved
        return None

    @staticmethod
    def _is_topcinema_response(response) -> bool:
        """Verify response came from a real TopCinema site (not an ad/parking page)."""
        if not response or getattr(response, "status_code", 0) != 200:
            return False
        final_url = str(getattr(response, "url", "") or "")
        netloc = urlparse(final_url).netloc.lower()
        body = (getattr(response, "text", "") or "")[:40000]
        body_lower = body.lower()
        if any(bad in body_lower for bad in ("sedoparking", "hugedomains", "domain is for sale")):
            return False
        return is_topcinema_host(netloc) or TopCinemaScraper._has_site_content(body)

    @staticmethod
    def _has_site_content(body: str) -> bool:
        return any(sig in body for sig in ("movies2023", "TopCinema", "توب سينما", "Small--Box", "Ajaxat/"))

    def _handle_response_redirect(self, response):
        """Detect and adapt to 301/302 redirects (or TopCinema domain changes) dynamically."""
        try:
            if response and getattr(response, "url", None):
                parsed = urlparse(response.url)
                if parsed.scheme in ("http", "https") and parsed.netloc:
                    is_tc = is_topcinema_host(parsed.netloc) or self._is_topcinema_response(response)
                    if is_tc:
                        resolved = f"{parsed.scheme}://{parsed.netloc}".rstrip('/')
                        if resolved != self.base_url:
                            self._set_active_domain(resolved)
                            self._save_domain_cache(resolved)
        except Exception:
            pass

    def _normalize_url_domain(self, url: str) -> str:
        """Rewrite legacy TopCinema domains to the current active domain while preserving the path."""
        if not url:
            return url
        try:
            if url.startswith("topcinema:/"):
                # Mirror-independent form saved by Watch Later.
                return self.base_url.rstrip("/") + url[len("topcinema:"):]
            parsed = urlparse(url)
            if is_topcinema_host(parsed.netloc):
                current_parsed = urlparse(self.base_url)
                if current_parsed.scheme and current_parsed.netloc:
                    return url.replace(
                        f"{parsed.scheme}://{parsed.netloc}",
                        f"{current_parsed.scheme}://{current_parsed.netloc}",
                    )
        except Exception:
            pass
        return url

    def _probe_candidate(self, cand: str, use_self_session: bool = False) -> Optional[str]:
        """Probe one candidate domain, following HTTP and HTML/JS redirects."""
        sess = self.session if use_self_session else requests.Session(impersonate="chrome120")
        try:
            url = cand
            for _ in range(3):
                response = sess.get(url, headers=HEADERS, timeout=4.0, allow_redirects=True)
                final_url = str(getattr(response, "url", "") or url)
                html_redir = self._extract_html_redirect(getattr(response, "text", ""), final_url)
                if html_redir:
                    url = html_redir
                    continue
                # Parked mirrors keep the name but serve an empty page, so a
                # candidate must show real site content before it is trusted.
                if self._is_topcinema_response(response) and self._has_site_content(response.text or ""):
                    parsed = urlparse(final_url)
                    return f"{parsed.scheme}://{parsed.netloc}".rstrip('/')
                return None
        except Exception:
            return None
        finally:
            if not use_self_session:
                try:
                    sess.close()
                except Exception:
                    pass
        return None

    def _discover_domain(self, force: bool = False) -> str:
        """Find active working domain by probing mirrors concurrently and following redirects."""
        if not force and DOMAIN_CACHE_FILE.exists():
            try:
                cache_data = json.loads(DOMAIN_CACHE_FILE.read_text())
                cached_url = cache_data.get("domain")
                # Trust cached domain for 7 days without blocking startup network probe.
                # Dead/blocked cached domains trigger force=True failover on first failed request.
                if cached_url and time.time() - cache_data.get("timestamp", 0) < 86400 * 7:
                    self._set_active_domain(cached_url)
                    return self.base_url
            except Exception:
                pass
        self._find_address()
        return self.base_url

    def check_address(self, candidate: Optional[str] = None) -> Optional[str]:
        """Confirm the address in use (or adopt a given one); None when nothing answers."""
        found = self._probe_candidate(candidate or self.base_url)
        if found:
            self._set_active_domain(found)
            self._save_domain_cache(found)
            return found
        return None if candidate else self._find_address()

    def _find_address(self) -> Optional[str]:
        candidates = []
        for item in [self.base_url, BASE_URL, *MIRROR_DOMAINS]:
            norm = (item or "").rstrip('/')
            if norm and norm not in candidates:
                candidates.append(norm)

        # If session.get was monkeypatched (e.g. unit tests), probe sequentially via self.session
        is_mocked = getattr(getattr(self.session, "get", None), "__self__", None) is not self.session
        if is_mocked or len(candidates) <= 1:
            for cand in candidates:
                resolved = self._probe_candidate(cand, use_self_session=True)
                if resolved:
                    self._set_active_domain(resolved)
                    self._save_domain_cache(resolved)
                    return resolved
            return None

        pool = ThreadPoolExecutor(max_workers=min(8, len(candidates)))
        try:
            futures = {pool.submit(self._probe_candidate, cand, False): cand for cand in candidates}
            for fut in as_completed(futures):
                try:
                    resolved = fut.result()
                except Exception:
                    resolved = None
                if resolved:
                    self._set_active_domain(resolved)
                    self._save_domain_cache(resolved)
                    return resolved
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        return None

    def _request(self, method: str, url: str, allow_failover: bool = True, **kwargs):
        """Execute GET/POST with domain normalization, redirect following, and auto-failover."""
        url = self._normalize_url_domain(url)
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        kwargs.setdefault("allow_redirects", True)

        def _send(target_url: str, req_kwargs: dict):
            fn = self.session.post if method.upper() == "POST" else self.session.get
            resp = fn(target_url, **req_kwargs)
            final_url = str(getattr(resp, "url", "") or target_url)
            is_post = method.upper() == "POST"
            if getattr(resp, "status_code", 0) == 200:
                html_redir = self._extract_html_redirect(getattr(resp, "text", ""), final_url)
                if html_redir:
                    resp = self.session.get(html_redir, **({"timeout": req_kwargs["timeout"]} if is_post else req_kwargs))
                    final_url = str(getattr(resp, "url", "") or html_redir)
            self._handle_response_redirect(resp)
            if is_post and urlparse(final_url).netloc != urlparse(target_url).netloc:
                # A moved site drops the form data and may answer with its homepage,
                # so the same request is repeated at the new address.
                moved = urlparse(self.base_url)
                if moved.netloc != urlparse(target_url).netloc:
                    resp = self.session.post(
                        urlparse(target_url)._replace(scheme=moved.scheme, netloc=moved.netloc).geturl(),
                        **self._readdress(req_kwargs, target_url))
                    self._handle_response_redirect(resp)
            return resp

        fail_statuses = (403, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526)
        last_exc = None
        response = None
        try:
            response = _send(url, kwargs)
        except Exception as exc:
            last_exc = exc

        needs_failover = last_exc is not None or (
            response is not None and getattr(response, "status_code", 0) in fail_statuses
        )
        if needs_failover and allow_failover and (time.monotonic() - self._last_failover_at) > 10.0:
            old_base = self.base_url
            self._last_failover_at = time.monotonic()
            new_base = self._discover_domain(force=True)
            if new_base and new_base != old_base:
                new_url = url.replace(old_base, new_base) if old_base in url else self._normalize_url_domain(url)
                return _send(new_url, self._readdress(kwargs, old_base))

        if last_exc is not None:
            raise last_exc
        return response
    
    def _readdress(self, kwargs: dict, old_url: str) -> dict:
        """Point Referer and Origin at the current address."""
        headers = kwargs.get("headers")
        if not isinstance(headers, dict):
            return dict(kwargs)
        old = "{0.scheme}://{0.netloc}".format(urlparse(old_url))
        return {**kwargs, "headers": {
            key: value.replace(old, self.base_url) if key in ("Referer", "Origin") and isinstance(value, str) else value
            for key, value in headers.items()}}

    def _get_endpoint(self, endpoint_type: str) -> str:
        base = self.base_url.rstrip('/')
        endpoints = {
            "search": f"{base}/wp-content/themes/movies2023/Ajaxat/Searching.php",
            "server": f"{base}/wp-content/themes/movies2023/Ajaxat/Single/Server.php",
            "trailer": f"{base}/wp-content/themes/movies2023/Ajaxat/Home/LoadTrailer.php"
        }
        return endpoints.get(endpoint_type, "")
    
    def search(self, query: str, content_type: Optional[str] = None) -> List[Dict]:
        return self.search_page(query, content_type=content_type)["results"]

    def search_page(self, query: str, page: int = 1, content_type: Optional[str] = None,
                    quick: bool = False) -> Dict:
        """One batch of results as {"results": [...], "more": bool}.

        Page 1 is the site's own title search, limited to 30 titles. Later pages
        come from its search listing, which mixes shows with single episodes.
        ``quick`` skips the slower listing when the title search finds nothing.
        """
        errors = []
        if page <= 1:
            headers = {**AJAX_HEADERS, "Referer": self.base_url, "Origin": self.base_url}
            cards = self._search_cards(errors, "/Searching.php", "POST", self._get_endpoint("search"),
                                       data={"query": query, "search": query, "type": content_type or "all"},
                                       headers=headers)
            results = self._search_results(cards or [], content_type)
            if results or (quick and cards is not None):
                return {"results": results, "more": len(cards) >= SEARCH_LIMIT}
        url = f"{self.base_url}/search/?query={quote(query)}"
        if content_type:
            url += f"&type={content_type}"
        # The title search has no pages, so its follow-up starts with the listing's first page.
        listing = max(1, page - 1)
        if listing > 1:
            url += f"&offset={listing}"
        soup = self._search_soup(errors, "/search", "GET", url)
        if soup is None:
            if page <= 1 and len(errors) < 2:
                return {"results": [], "more": False}
            raise SiteUnavailable("The site did not answer the search. Check your connection, then retry.")
        later = [int(number) for link in soup.select(".page-numbers[href], .page-numbers a[href]")
                 for number in re.findall(r"offset=(\d+)", link["href"])]
        return {"results": self._search_results(soup.select(".Small--Box"), content_type),
                "more": any(number > listing for number in later)}

    def _search_soup(self, errors, expected_path, method, url, **kwargs):
        """The parsed answer, or None when the reply did not come from the search page."""
        try:
            response = self._request(method, url, **kwargs)
            final_path = urlparse(str(getattr(response, "url", "") or url)).path
            if response.status_code == 200 and expected_path in final_path:
                return BeautifulSoup(response.text, "html.parser")
            errors.append(f"HTTP {response.status_code} from {final_path or '/'}")
        except Exception as exc:
            errors.append(str(exc))
        logger.debug("Search request failed: %s", errors[-1])
        return None

    def _search_cards(self, errors, expected_path, method, url, **kwargs):
        soup = self._search_soup(errors, expected_path, method, url, **kwargs)
        return None if soup is None else soup.select(".Small--Box")

    def _search_results(self, cards, content_type=None) -> List[Dict]:
        results, seen_urls = [], set()
        for card in cards:
            result = self._parse_search_result(card)
            if not result or result["url"] in seen_urls:
                continue
            if content_type and result.get("type") != content_type:
                continue
            seen_urls.add(result["url"])
            results.append(result)
        return self._deduplicate_search_results(results)

    def _deduplicate_search_results(self, results: List[Dict]) -> List[Dict]:
        deduped = []
        seen = {}
        
        for r in results:
            content_type = r.get('type', 'unknown')
            raw_title = r.get('title', '')
            cleaned_name = clean_show_title(raw_title)
            norm_key_name = cleaned_name.lower() if cleaned_name else raw_title.lower()
            
            if content_type in ('series', 'anime'):
                key = (content_type, norm_key_name)
            elif content_type == 'movie':
                year = r.get('metadata', {}).get('year')
                key = (content_type, norm_key_name, year) if year else (content_type, norm_key_name)
            else:
                key = (content_type, r.get('url'))
                
            if key not in seen:
                seen[key] = len(deduped)
                entry = dict(r)
                deduped.append(entry)
            else:
                idx = seen[key]
                existing = deduped[idx]
                curr_url = unquote(r.get('url', ''))
                exist_url = unquote(existing.get('url', ''))
                
                # Prefer canonical /series/ or /anime/ landing page URL over individual episode post URLs
                is_curr_canonical = ('/series/' in curr_url or '/anime/' in curr_url) and not ('الحلقة' in curr_url or 'episode' in curr_url.lower())
                is_exist_canonical = ('/series/' in exist_url or '/anime/' in exist_url) and not ('الحلقة' in exist_url or 'episode' in exist_url.lower())
                
                if is_curr_canonical and not is_exist_canonical:
                    existing['url'] = r['url']
                    existing['title'] = r['title']
                
                # Merge richer metadata if missing in existing
                for meta_k, meta_v in r.get('metadata', {}).items():
                    if meta_v and not existing.get('metadata', {}).get(meta_k):
                        existing.setdefault('metadata', {})[meta_k] = meta_v
                        
        return deduped

    def get_latest_episodes(self, limit=15, max_pages=6) -> List[Dict]:
        """Collect distinct shows from the homepage and its linked episode archive."""
        if limit <= 0:
            return []
        section = self._latest_home_section('episode')
        results, seen = [], set()
        def collect(cards):
            for episode in self._parse_latest_cards(cards, 'episode'):
                name = clean_text(episode.get('show_title', '')).casefold()
                key = (episode.get('show_type'), name or episode['url'])
                if key not in seen:
                    seen.add(key)
                    results.append(episode)
                if len(results) >= limit:
                    break
        collect(section)
        link = section.select_one('.Title--Box a[href]')
        next_url = self._episode_archive_url(link['href']) if link else None
        visited = set()
        for page_number in range(1, max(0, min(max_pages, 10)) + 1):
            if len(results) >= limit or not next_url:
                break
            parts = urlparse(next_url)
            marker = (unquote(parts.path).rstrip('/').casefold(), tuple(sorted(parse_qsl(parts.query))))
            if marker in visited:
                break
            visited.add(marker)
            response = self._request("GET", next_url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            response.raise_for_status()
            self._handle_response_redirect(response)
            soup = BeautifulSoup(response.text, 'html.parser')
            listing = soup.select_one('.Posts--List')
            if listing is None:
                raise ValueError('The episode archive layout was not recognized. Retry the catalog.')
            collect(listing)
            next_link = soup.select_one('a[rel~=next]')
            if next_link is None:
                next_link = next((a for a in soup.select('.page-numbers a[href]')
                    if a.get_text(strip=True).casefold() in ('»', 'التالي', 'next', str(page_number + 1))), None)
            next_url = self._episode_archive_url(next_link['href'], next_url) if next_link else None
        return results[:limit]

    def _episode_archive_url(self, href, base=None):
        target = self._normalize_url_domain(urljoin(base or self.base_url + '/', href))
        parts = urlparse(target)
        if parts.scheme not in ('http', 'https') or parts.netloc != urlparse(self.base_url).netloc:
            return None
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query['key'] = 'episodes'
        return parts._replace(query=urlencode(query), fragment='').geturl()

    def get_category(self, path: str) -> Dict:
        """One page of a catalogue list as {"results": [...], "next": path or None}."""
        listing, following = self._listing(path)
        return {"results": self._search_results(listing.select(".Small--Box")), "next": following}

    def get_collections(self, path: str) -> Dict:
        """One page of movie series, such as every Jumanji film together."""
        listing, following = self._listing(path)
        results = []
        for card in listing.select(".Small--Box"):
            item = self._parse_search_result(card)
            if item:
                number = card.select_one(".Collection")
                count = re.search(r"\d+", number.get_text()) if number else None
                results.append({**item, "type": "collection", "title": collection_name(item["title"]),
                                "count": int(count.group()) if count else None})
        return {"results": results, "next": following}

    def get_collection(self, url: str) -> List[Dict]:
        """The movies of one collection, oldest first."""
        response = self._request("GET", url)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        # A second group on the page only holds unrelated suggestions.
        group = soup.select_one(".allseasonss") or soup.select_one(".Blocks--List")
        if group is None:
            raise ValueError("The collection layout was not recognized.")
        movies = self._search_results(group.select(".Small--Box"))

        def year(movie):
            found = re.findall(r"\b(?:19|20)\d\d\b", movie["title"])
            return int(found[-1]) if found else 9999
        return sorted(movies, key=year)

    def _listing(self, path: str):
        """(cards container, path of the next page or None)."""
        response = self._request("GET", self.base_url + quote(path, safe="/?=&%"))
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        listing = soup.select_one(".Posts--List")
        if listing is None:
            raise ValueError("The list layout was not recognized.")
        page = re.search(r"/page/(\d+)", path)
        wanted = str(int(page.group(1)) + 1 if page else 2)
        link = next((a for a in soup.select(".page-numbers a[href], a.page-numbers[href]")
                     if re.search(rf"/page/{wanted}(?:/|$)", urlparse(a["href"]).path)), None)
        # Past its last page the site still links onward, to empty pages.
        target = urlparse(link["href"]) if link and listing.select_one(".Small--Box") else None
        return listing, unquote(target.path) + (f"?{target.query}" if target.query else "") if target else None

    def get_latest_movies(self) -> List[Dict]:
        return self._latest_added('movie')

    def _latest_added(self, kind) -> List[Dict]:
        return self._parse_latest_cards(self._latest_home_section(kind), kind)

    def _latest_home_section(self, kind):
        """Use the explicitly labelled homepage section, never the promo slider.

        Preserve provider order and deduplicate page URLs. The episode getter
        groups these cards by show. Fail visibly when a layout is unrecognized.
        """
        response = self._request("GET", self.base_url + '/', timeout=REQUEST_TIMEOUT, allow_redirects=True)
        response.raise_for_status()
        self._handle_response_redirect(response)
        soup = BeautifulSoup(response.text, 'html.parser')
        wanted = 'الحلقات' if kind == 'episode' else 'الأفلام'
        section = None
        for block in soup.select('.Wide--Contents'):
            heading = block.select_one('.Title--Box h3')
            label = clean_text(heading.get_text()) if heading else ''
            if wanted.replace('أ', 'ا') in label.replace('أ', 'ا') and 'المضافة' in label:
                section = block
                break
        if section is None:
            raise ValueError('The latest-added catalog section was not found. The site layout may have changed.')
        return section

    def _parse_latest_cards(self, section, kind):
        results, seen = [], set()
        for card in section.select('.Small--Box'):
            item = self._parse_search_result(card)
            if not item:
                continue
            url = self._normalize_url_domain(urljoin(self.base_url + '/', item['url']))
            parsed = urlparse(url)
            if parsed.scheme not in ('http', 'https') or parsed.netloc != urlparse(self.base_url).netloc:
                continue
            url = parsed._replace(fragment='').geturl()
            if url in seen:
                continue
            item['url'] = url
            if kind == 'movie':
                if item['type'] != 'movie':
                    continue
            else:
                text = unquote(url) + ' ' + item['title']
                number = re.search(r'(?:الحلقة|حلقة|episode|ep)[\s\-_:]+(\d+(?:\.\d+)?)', text, re.I)
                if not number:
                    continue
                title = re.split(r'\s+(?:الموسم[\s-]|الحلقة[\s-]|(?:season|episode|ep)\s*\d|S\d+(?:E\d+)?)',
                                 item['title'], maxsplit=1, flags=re.I)[0]
                item.update(type='episode', show_type='anime' if item['type'] == 'anime' else 'series', show_title=clean_show_title(title),
                    episode_number=number[1], display_number=number[1],
                    season_number=extract_season_number(text), season_part=extract_season_part(text))
            seen.add(url)
            results.append(item)
        return results

    def get_episode_context(self, episode: Dict) -> Dict:
        """Resolve the selected episode's parent show lazily for shared history."""
        url = self._normalize_url_domain(episode['url'])
        response = self._request("GET", url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        response.raise_for_status()
        self._handle_response_redirect(response)
        soup = BeautifulSoup(response.text, 'html.parser')
        context = dict(episode, url=url, show_url=url)
        # The episode remains playable even if a parent-show link is unavailable.
        for anchor in soup.select('.breadcrumbs a[href], .breadcrumb a[href]'):
            target = self._normalize_url_domain(urljoin(self.base_url + '/', anchor['href']))
            path = unquote(urlparse(target).path)
            if (urlparse(target).netloc == urlparse(self.base_url).netloc and
                    ('/series/' in path or '/anime/' in path) and
                    not re.search(r'الموسم|الحلقة|season|episode|/s\d', path, re.I)):
                context['show_url'] = target
                context['show_title'] = clean_show_title(anchor.get_text(' ', strip=True)) or episode['show_title']
                break
        return context
    
    def _parse_search_result(self, item) -> Optional[Dict]:
        try:
            link = item.find("a")
            if not link or not link.get("href"):
                return None
            
            url = link["href"]
            
            title_elem = item.select_one(".title") or item.select_one(".Title") or item.find("h3")
            title = clean_text(title_elem.get_text()) if title_elem else clean_text(link.get("title", "Unknown"))
            
            show_type = "movie"
            if "anime" in url.lower() or "انمي" in title or "anime" in title.lower():
                show_type = "anime"
            elif "مسلسل" in url or "/series/" in url or "مسلسل" in title:
                show_type = "series"
            elif "فيلم" in url or "/movie/" in url or "فيلم" in title:
                show_type = "movie"
            
            metadata = {}
            
            quality_candidates = []
            
            ribbon = item.select_one(".ribbon")
            if ribbon:
                quality_candidates.append(clean_text(ribbon.get_text()))
            
            # 2. List items - second item is often quality, but let's scan all
            list_items = item.select("ul.liList li")
            for li in list_items:
                text = clean_text(li.get_text())
                # Check if it looks like quality (contains 1080p, 720p, BluRay, WEB-DL, etc)
                if any(q in text.upper() for q in ['1080P', '720P', '480P', 'BLURAY', 'WEB-DL', 'WEBRIP', 'HDCAM']):
                     quality_candidates.append(text)
                
                # Check for rating (contains star icon or numbers)
                if li.select_one(".fa-star") or "imdb" in li.get("class", []):
                    match = re.search(r'(\d+(?:\.\d+)?)', text)
                    if match:
                        metadata["rating"] = float(match.group(1))
            
            # Prefer longest quality string found (e.g. "1080p BluRay" > "1080p")
            if quality_candidates:
                metadata["quality"] = max(quality_candidates, key=len)
            
            # Year
            year_elem = item.find("span", class_=re.compile("year"))
            if year_elem:
                year_text = clean_text(year_elem.get_text())
                match = re.search(r'(\d{4})', year_text)
                if match:
                    metadata["year"] = int(match.group(1))
            
            # Poster
            img = item.find("img")
            if img:
                poster = img.get("data-src") or img.get("src")
                if poster:
                    metadata["poster"] = poster
            
            return {
                "title": title,
                "url": url,
                "type": show_type,
                "metadata": metadata
            }
        
        except Exception as e:
            logger.warning("Failed to parse search result: %s", e)
            self.last_error = f"Failed to parse search result: {e}"
            return None
    
    def get_show_details(self, url: str) -> Optional[Dict]:
        try:
            decoded_url = unquote(url)
            if "فيلم" in decoded_url or "/movie/" in decoded_url:
                return self.get_movie_details(url)
            elif "انمي" in decoded_url or "/anime/" in decoded_url:
                return self.get_series_details(url, show_type="anime")
            elif "مسلسل" in decoded_url or "/series/" in decoded_url:
                return self.get_series_details(url, show_type="series")
            else:
                result = self.get_series_details(url)
                if result and result.get("seasons"):
                    return result
                return self.get_movie_details(url)
        
        except Exception as e:
            logger.error("Failed to get show details for %s: %s", url, e)
            self.last_error = f"Failed to get show details: {e}"
            return None
    
    def get_movie_details(self, url: str) -> Optional[Dict]:
        url = self._normalize_url_domain(url)
        try:
            response = self._request("GET", url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, "html.parser")
            
            details = self._parse_metadata(soup, url)
            details["type"] = "movie"
            
            movie_id = self._extract_content_id(url, soup)
            
            base_url = url.rstrip('/')
            watch_url = f"{base_url}/watch/"
            
            if not movie_id:
                try:
                    w_resp = self.session.get(watch_url, timeout=REQUEST_TIMEOUT)
                    if w_resp.status_code == 200:
                        w_soup = BeautifulSoup(w_resp.text, "html.parser")
                        movie_id = self._extract_content_id(watch_url, w_soup)
                        
                        if not details.get("quality"):
                             desc = w_soup.find("meta", {"name": "description"})
                             if desc:
                                 content = desc.get("content", "")
                                 if "بجودة" in content:
                                     match = re.search(r'بجودة\s+([A-Za-z0-9\-]+)', content)
                                     if match:
                                         details["metadata"]["quality"] = match.group(1)
                except Exception as e:
                    pass
            
            # Fetch direct streaming/download servers (excluding browser embeds)
            details["servers"] = self.get_servers(movie_id or "", url)
            
            return details
        
        except Exception as e:
            logger.error("Failed to get movie details for %s: %s", url, e)
            self.last_error = f"Failed to get movie details: {e}"
            return None
    
    def get_series_details(self, url: str, show_type: str = "series") -> Optional[Dict]:
        url = self._normalize_url_domain(url)
        try:
            response = self._request("GET", url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, "html.parser")
            
            details = self._parse_metadata(soup, url)
            details["type"] = show_type
            
            season_boxes = soup.find_all("div", class_=lambda c: c and "Small--Box" in c and "Season" in c)
            season_links = []
            seen_urls = set()
            
            if season_boxes:
                for box in season_boxes:
                    link = box.find("a", href=True)
                    if link and link.get("href"):
                        season_url = link["href"]
                        if season_url not in seen_urls:
                            seen_urls.add(season_url)
                            season_links.append(season_url)
            
            if not season_links:
                for link in soup.find_all("a", href=True):
                    href = link["href"]
                    text = link.get_text().lower()
                    title = link.get("title", "").lower()
                    
                    if (("/series/" in href or "/anime/" in href) and
                        ("الموسم" in href or "season" in href or 
                         "season" in text or "الموسم" in title)):
                        if href not in seen_urls:
                            seen_urls.add(href)
                            season_links.append(href)
            
            if not season_links:
                if show_type != "movie":
                     season_links = [url]
            
            seasons = []
            for season_url in season_links:
                season_num = extract_season_number(season_url)
                season_part = extract_season_part(season_url)
                
                if season_num >= 100:
                    if season_part:
                        display_label = f"Final Season {season_part}"
                    else:
                        display_label = "Final Season"
                elif season_part:
                    display_label = f"Season {season_num} {season_part}"
                else:
                    display_label = f"Season {season_num}"
                
                seasons.append({
                    "season_number": season_num,
                    "season_part": season_part,
                    "display_label": display_label,
                    "url": season_url,
                    "poster": None,
                    "episodes": []
                })
            
            seasons.sort(key=lambda s: s.get("season_number", 999))
            details["seasons"] = seasons
            
            return details
        
        except Exception as e:
            logger.exception("Failed to get series details for %s: %s", url, e)
            self.last_error = f"Failed to get series details: {e}"
            return None
    
    def _parse_metadata(self, soup: BeautifulSoup, url: str) -> Dict:
        metadata = {"url": url}
        
        title_elem = soup.find("h1", class_="post-title") or \
                     soup.find("h1") or \
                     soup.find("h2", class_=re.compile("title"))
                     
        if title_elem:
            metadata["title"] = clean_text(title_elem.get_text())
        else:
            metadata["title"] = "Unknown Title"
        
        poster = soup.find("img", class_=re.compile("poster"))
        if poster:
            poster_url = poster.get("data-src") or poster.get("src")
            if poster_url:
                metadata["poster"] = poster_url
        
        synopsis_elem = soup.find("div", class_=re.compile("synopsis|description|story"))
        if synopsis_elem:
            metadata["synopsis"] = clean_text(synopsis_elem.get_text())
        
        # Only the title's own rating box; other "IMDb" texts belong to menus and other titles.
        rating_elem = soup.select_one(".imdbR")
        match = re.search(r'\d+(?:\.\d+)?', rating_elem.get_text(" ")) if rating_elem else None
        if match and 0 < float(match.group()) <= 10:
            metadata["imdb_rating"] = float(match.group())
        
        tax = soup.find('ul', class_='RightTaxContent')
        if tax:
            key_mapping = {
                "قسم المسلسل": "category", "قسم الفيلم": "category", "نوع المسلسل": "genres",
                "نوع الفيلم": "genres", "النوع": "genres", "جودة المسلسل": "quality",
                "جودة الفيلم": "quality", "عدد الحلقات": "episode_count", "توقيت المسلسل": "duration",
                "توقيت الفيلم": "duration", "مدة الفيلم": "duration", "موعد الصدور": "release_year",
                "سنة الانتاج": "release_year", "لغة المسلسل": "language", "لغة الفيلم": "language",
                "دولة المسلسل": "country", "دولة الفيلم": "country", "المخرجين": "directors",
                "المخرج": "directors", "بطولة": "cast"
            }
            
            for li in tax.find_all('li'):
                key_el = li.find('span')
                if key_el:
                    raw_key = clean_text(key_el.get_text().replace(':', ''))
                    key = key_mapping.get(raw_key)
                    
                    if key:
                        val_text = ""
                        links = [a.get_text(strip=True) for a in li.find_all('a') if a.get_text(strip=True)]
                        if links:
                            if key in ["genres", "cast", "directors"]:
                                metadata[key] = links
                                val_text = ", ".join(links)
                            else:
                                val_text = links[0]
                                # "1080p WEB-DL" and "720p WEB-DL" are separate links.
                                metadata[key] = ", ".join(links) if key == "quality" else val_text
                        else:
                            val_text = clean_text(li.get_text(" ").replace(key_el.get_text(), ''))
                            metadata[key] = val_text
                        
                        if key == "release_year" and "year" not in metadata:
                             match = re.search(r'(\d{4})', val_text)
                             if match: metadata["year"] = int(match.group(1))

        if "quality" not in metadata:
             desc_elem = soup.find("meta", {"name": "description"}) or soup.find("meta", property="og:description")
             if desc_elem:
                 content = desc_elem.get("content", "")
                 match = re.search(r'(?:بجودة|quality)\s+([A-Za-z0-9\-\.]+)', content, re.IGNORECASE)
                 if match:
                     metadata["quality"] = match.group(1)

        if "genres" not in metadata:
            genres = []
            genre_links = soup.find_all("a", href=re.compile("genre"))
            for link in genre_links:
                genre = clean_text(link.get_text())
                if genre:
                    genres.append(genre)
            if genres:
                metadata["genres"] = genres
        
        trailer_button = soup.find("a", class_=re.compile("trailer"))
        if trailer_button and trailer_button.get("data-url"):
            trailer_url = self._get_trailer_url(url, trailer_button["data-url"])
            if trailer_url:
                metadata["trailer"] = trailer_url
        
        return metadata
    
    def _parse_season(self, season_url: str) -> Optional[Dict]:
        season_url = self._normalize_url_domain(season_url)
        try:
            season_num = extract_season_number(season_url)
            
            # Prepare list URL (use /list/ endpoint)
            base_url = season_url.rstrip('/')
            
            # Fix: Check if we are already on a list page or need to convert
            # Many anime pages like /anime/one-piece/ need /list/ to show all episodes
            # But specific season pages might not.
            # safe assumption: try fetching the base URL first to see if it has episodes
            # If not, try /list/
            
            # Let's try to detect if we need /list/
            # If the URL is `.../anime-name/` or `.../series-name/`, it often needs `/list` for full pagination
            # But if it is `.../season-1/`, it might not.
            
            use_list_endpoint = False
            if not base_url.endswith('/list'):
                 # Heuristic: if page doesn't have episodes, we might need /list
                 # But we can't fetch twice efficiently.
                 # Python scraper logic usually enforced /list for series to get linear list.
                 use_list_endpoint = True
                 list_url_candidate = base_url + '/list'
            else:
                 list_url_candidate = base_url

            # Collect all episodes from all pages
            all_episodes = []
            poster = None
            seen_urls = set()
            page = 1
            max_pages = 50  # Safety limit
            
            # Start loop
            first_try_url = list_url_candidate if use_list_endpoint else base_url
            
            # If first try fails (404), fallback to base_url without /list
            fallback_mode = False

            while page <= max_pages:
                # Build page URL
                if page == 1:
                    current_url = first_try_url if not fallback_mode else base_url
                else:
                    if fallback_mode:
                        current_url = f"{base_url}/?page={page}"
                    else:
                        current_url = f"{first_try_url}/?page={page}"
                
                try:
                    response = self._request("GET", current_url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                    
                    # If /list 404s, try fallback immediately
                    if response.status_code == 404 and page == 1 and use_list_endpoint and not fallback_mode:
                        fallback_mode = True
                        continue
                        
                    response.raise_for_status()
                    
                    soup = BeautifulSoup(response.text, "html.parser")
                    
                    if page == 1 and poster is None:
                        poster_img = soup.find("img", class_=re.compile("poster"))
                        if poster_img:
                            poster = poster_img.get("data-src") or poster_img.get("src")
                    
                    # Find episode links - Method 1: Look for .allepcont .row > a
                    episode_anchors = soup.select(".allepcont .row > a")
                    
                    # Method 2: Broader search if Method 1 fails
                    if not episode_anchors:
                        episode_anchors = soup.select(".allepcont a")
                    
                    # Method 3: Look for any links with episode indicators
                    if not episode_anchors:
                        episode_anchors = []
                        for link in soup.find_all("a", href=True):
                            title = link.get("title", "")
                            text = link.get_text()
                            href = link["href"]
                            
                            # Check if it looks like an episode link
                            # Added: specific check for class "overlay" which is common in grid layouts
                            if (link.select_one(".epnum") or 
                                "الحلقة" in title or "Episode" in title or
                                "الحلقة" in text or "Episode" in text or
                                "episode" in href.lower() or 
                                ("watch" in href and "button" in link.get("class", []))):
                                episode_anchors.append(link)
                            
                            # Fallback for grid layouts where <a> wraps everything
                            if not episode_anchors and ("anime" in href or "series" in href) and "watch" not in href:
                                # This handles cases where episodes are just listed as regular links in a grid
                                # But we must be careful not to pick up unrelated links
                                if re.search(r'\d+', text) or re.search(r'\d+', title):
                                     # Weak check but might be necessary for some layouts
                                     pass

                    # SPECIAL FIX FOR TOPCINEMA ANIME SEASONS
                    # Sometimes the season page lists episodes in `.Episodes--Seasons--Episodes a`
                    if not episode_anchors:
                         episode_anchors = soup.select(".Episodes--Seasons--Episodes a")

                    # If no episodes found, we've reached the end
                    if not episode_anchors:
                        break
                    
                    # Parse episodes from this page
                    page_episodes = []
                    for anchor in episode_anchors:
                        href = anchor.get("href")
                        if not href or href in seen_urls:
                            continue
                        seen_urls.add(href)
                        
                        episode_data = self._parse_episode_link(anchor, href)
                        if episode_data:
                            page_episodes.append(episode_data)
                    
                    # If no new episodes found, we're done
                    if not page_episodes:
                        break
                    
                    all_episodes.extend(page_episodes)
                    
                    # Check if there's a next page by looking for pagination
                    next_page = soup.select_one('.page-numbers.next') or \
                                soup.select_one(f'a[href*="page={page + 1}"]')
                    
                    if not next_page:
                        break
                    
                    page += 1
                    
                except Exception as e:
                    # If page fetch fails, stop pagination
                    if page == 1:
                        raise  # Re-raise if first page fails
                    break
            
            # Sort episodes by number
            all_episodes.sort(key=lambda e: parse_episode_number(e.get("episode_number", "")))
            
            return {
                "season_number": season_num,
                "poster": poster,
                "episodes": all_episodes
            }
        
        except Exception as e:
            logger.warning("Failed to parse season %s: %s", season_url, e)
            self.last_error = f"Failed to parse season: {e}"
            return None
    
    def _parse_episode_link(self, link_elem, url: str) -> Optional[Dict]:
        try:
            if url and not url.startswith(('http:', 'https:')):
                url = urljoin(self.base_url, url)
            
            if '/category/' in url or '/genre/' in url:
                return None
            
            ep_text = clean_text(link_elem.get_text())
            title_attr = link_elem.get("title", "")
            
            # Try URL first (more reliable) - Arabic or English
            ep_match = re.search(r'(?:الحلقة|episode|ep)[- ]?(\d+(?:\.\d+)?)', url, re.IGNORECASE)
            
            # Detect special episodes
            is_special = False
            special_type = None
            if re.search(r'(?:ova|special|movie|خاص)', url, re.IGNORECASE):
                is_special = True
                if 'ova' in url.lower():
                    special_type = 'OVA'
                elif 'movie' in url.lower():
                    special_type = 'Movie'
                else:
                    special_type = 'Special'
            
            if not ep_match:
                # Try title attribute
                ep_match = re.search(r'(\d+(?:\.\d+)?)', title_attr)
            if not ep_match:
                # Try text content
                ep_match = re.search(r'(\d+(?:\.\d+)?)', ep_text)
            
            # Handle episodes without numbers
            if not ep_match:
                if is_special:
                    ep_num_str = special_type
                    display_num = f"[{special_type}]"
                else:
                    # Extract any meaningful text or use URL hash
                    ep_num_str = "0"
                    display_num = "[No Number]"
            else:
                ep_num_str = None
                for group in ep_match.groups():
                    if group:
                        ep_num_str = group
                        break
                
                if not ep_num_str:
                    return None
                
                display_num = f"{special_type} {ep_num_str}" if special_type else ep_num_str
            
            # Clean the title - remove episode numbers, quality, ratings, and metadata tags
            clean_title = clean_arabic_title(ep_text or title_attr or "")
            junk_patterns = [
                r'\b(?:1080p|720p|480p|360p)\b',
                r'\b(?:WEB-DL|BluRay|HDTV|CAM)\b',
                r'\b(?:x264|x265|HEVC)\b',
                r'\b\d+\.\d*\b',
                r'\b\.\d+\b',
                r'\b\d+\.\b',
                r'[★⭐]\s*\d+\.?\d*',
                r'\[\s*\d+\.?\d*\s*\]',
                r'\b(?:Season|الموسم)\s*\d+',
                r'\b(?:Episode|الحلقة)\s*\d+',
            ]
            for pat in junk_patterns:
                clean_title = re.sub(pat, '', clean_title, flags=re.IGNORECASE)
            # Remove the episode number from title if it's just duplicating
            clean_title = re.sub(r'\b' + re.escape(str(ep_num_str)) + r'\b', '', clean_title).strip()
            if not clean_title or clean_title.isspace():
                clean_title = ""
            
            # Don't fetch servers during initial parsing - do it lazily when needed
            return {
                "episode_number": ep_num_str,
                "display_number": display_num,
                "title": clean_title,
                "url": url,
                "is_special": is_special,
                "servers": []  # Will be populated on demand
            }
        
        except Exception:
            return None
    
    # --- Servers ---
    
    def get_servers(self, content_id: str, referer: str, max_servers: int = 10) -> List[Dict]:
        servers = []
        seen_urls = set()
        answered, failure = False, None
        
        referer = self._normalize_url_domain(referer)
        # Parse genuine direct download/streaming server links from the /download/ page (VideoTube, UpDown, etc.)
        # Excludes browser iframe embeds completely as cenima-cli streams directly in mpv.
        clean_base = re.sub(r'/(?:watch|download)/?$', '', referer.rstrip('/'))
        dl_candidates = [
            f"{clean_base}/download/",
            clean_base,
            referer
        ]
        
        for dl_url in dl_candidates:
            try:
                resp_page = self._request("GET", dl_url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                answered = answered or resp_page.status_code == 200
                if resp_page.status_code == 200:
                    soup_page = BeautifulSoup(resp_page.text, "html.parser")
                    download_anchors = soup_page.select("a.downloadsLink")
                    if download_anchors:
                        for a in download_anchors:
                            href = a.get("href")
                            if not href or href in seen_urls:
                                continue
                            seen_urls.add(href)
                            
                            server_label = a.select_one("span").text.strip() if a.select_one("span") else "Server"
                            quality_label = a.select_one("p").text.strip() if a.select_one("p") else ""
                            display_name = f"{server_label} ({quality_label})" if quality_label else server_label
                            
                            servers.append({
                                "name": f"{display_name}",
                                "server_number": len(servers),
                                "embed_url": href,
                                "video_url": None  # Resolved lazily or during health check
                            })
                        break
                else:
                    failure = f"HTTP {resp_page.status_code}"
            except Exception as exc:
                failure = exc

        # Fallback: scrape /watch/ AJAX server list if /download/ yielded no servers
        if not servers:
            watch_url = f"{clean_base}/watch/"
            try:
                w_resp = self._request("GET", watch_url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                answered = answered or w_resp.status_code == 200
                if w_resp.status_code == 200:
                    w_soup = BeautifulSoup(w_resp.text, "html.parser")
                    cid = content_id or self._extract_content_id(watch_url, w_soup)
                    ajax_url = f"{self.base_url}/wp-content/themes/movies2023/Ajaxat/Single/Server.php"
                    ajax_headers = {**AJAX_HEADERS, "Referer": watch_url, "Origin": self.base_url}
                    for li in w_soup.select("ul.servers-list li, .server--item, li[data-server]"):
                        if len(servers) >= max_servers:
                            break
                        srv_idx = li.get("data-server")
                        data_id = li.get("data-id") or cid
                        srv_name = clean_text(li.get_text()) or f"Server {len(servers) + 1}"
                        if srv_idx is None or not data_id:
                            continue
                        try:
                            s_resp = self._request(
                                "POST",
                                ajax_url,
                                data={"id": data_id, "i": srv_idx},
                                headers=ajax_headers,
                                timeout=REQUEST_TIMEOUT,
                            )
                            if s_resp.status_code == 200:
                                s_soup = BeautifulSoup(s_resp.text, "html.parser")
                                iframe = s_soup.find("iframe", src=True)
                                if iframe and iframe["src"] not in seen_urls:
                                    seen_urls.add(iframe["src"])
                                    servers.append({
                                        "name": f"{srv_name}",
                                        "server_number": len(servers),
                                        "embed_url": iframe["src"],
                                        "video_url": None,
                                    })
                        except Exception:
                            continue
            except Exception as exc:
                failure = exc
        
        if not servers and not answered and failure is not None:
            # "No servers" would be wrong: the site never answered.
            self.last_error = f"Failed to load servers: {failure}"
        return servers
    
    def _extract_content_id(self, url: str, soup: Optional[BeautifulSoup] = None) -> Optional[str]:
        try:
            if not soup:
                url = self._normalize_url_domain(url)
                response = self.session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                self._handle_response_redirect(response)
                soup = BeautifulSoup(response.text, "html.parser")
            
            # 1. Check for Li elements in the server list (MOST RELIABLE for movies)
            for selector in ["ul.servers-list li", ".server--item", "li[data-server]"]:
                for li in soup.select(selector):
                    if li.get("data-id"):
                        return li.get("data-id")

            # 2. Look for data-id attributes generally
            for elem in soup.find_all(attrs={"data-id": True}):
                content_id = elem.get("data-id")
                if content_id and content_id.isdigit():
                    return content_id
            
            # 3. Look for postid class (WordPress common)
            # <div class="post-1234 ...">
            for cls in soup.find_all(class_=re.compile(r"post-\d+")):
                for c in cls.get("class", []):
                    if c.startswith("post-"):
                        try:
                            pid = c.split("-")[1]
                            if pid.isdigit():
                                return pid
                        except:
                            pass
                            
            # 4. Fallback: search in scripts
            scripts = soup.find_all("script")
            for script in scripts:
                if script.string:
                    # id="123" or id='123'
                    match = re.search(r'id["\']?\s*[:=]\s*["\']?(\d+)', script.string)
                    if match:
                        return match.group(1)
                    # p=123 (shortlink in script)
                    match = re.search(r'p=(\d+)', script.string)
                    if match:
                         return match.group(1)
                    # "post_id": 123
                    match = re.search(r'"post_id"\s*:\s*(\d+)', script.string)
                    if match:
                        return match.group(1)
                    # var post_id = 123;
                    match = re.search(r'var\s+post_id\s*=\s*(\d+)', script.string)
                    if match:
                        return match.group(1)

            # 5. Check link rel=shortlink
            shortlink = soup.find("link", rel="shortlink")
            if shortlink and shortlink.get("href"):
                 match = re.search(r'p=(\d+)', shortlink["href"])
                 if match:
                     return match.group(1)
            
            # 6. Check for specific TopCinema player div
            play_div = soup.find(id="play")
            if play_div and play_div.get("data-id"):
                return play_div.get("data-id")

            return None
        
        except Exception:
            return None
    
    def _get_trailer_url(self, page_url: str, form_url: str) -> Optional[str]:
        try:
            data = f"href={quote(form_url, safe=':/')}"
            headers = AJAX_HEADERS.copy()
            headers["Referer"] = quote(page_url, safe=':/')
            
            response = self.session.post(
                self._get_endpoint("trailer"),
                headers=headers,
                data=data.encode('utf-8'),
                timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, "html.parser")
            iframe = soup.find("iframe")
            
            if iframe and iframe.get("src"):
                trailer_url = iframe["src"].strip()
                if trailer_url.startswith(('http://', 'https://')):
                    return trailer_url
            
            return None
        
        except Exception:
            return None
    
    def fetch_season_episodes(self, season: Dict) -> List[Dict]:
        if season.get("episodes"):
            return season["episodes"]
        
        season_url = season.get("url")
        if not season_url:
            return []
        
        season_data = self._parse_season(season_url)
        if season_data and season_data.get("episodes"):
            season["episodes"] = season_data["episodes"]
            season["poster"] = season_data.get("poster")
            return season["episodes"]
        
        return []
    
    def fetch_episode_servers(self, episode: Dict) -> List[Dict]:
        if episode.get("servers"):
            return episode["servers"]
        
        url = episode.get("url")
        if not url:
            return []
        
        servers = self.get_servers("", url)
        episode["servers"] = servers
        return servers
    
    def search_movies(self, query: str) -> List[Dict]:
        return self.search(query, content_type="movie")
    
    def search_series(self, query: str) -> List[Dict]:
        return self.search(query, content_type="series")
    
    def search_anime(self, query: str) -> List[Dict]:
        return self.search(query, content_type="anime")
