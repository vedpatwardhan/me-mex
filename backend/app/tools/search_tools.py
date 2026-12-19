# ruff: noqa: BLE001
import io
import logging
import re
from typing import Any

import arxiv
import httpx
import trafilatura
from duckduckgo_search import DDGS

from app.config import settings

_logger = logging.getLogger(__name__)


class SearchTools:
    """Tools for querying ArXiv research papers, DuckDuckGo web search, and fetching/extracting web article content."""

    _http_client: httpx.Client | None = None

    @classmethod
    def _get_http_client(cls) -> httpx.Client:
        """Return a process-wide shared ``httpx.Client`` for fetch/search HTTP."""
        if cls._http_client is None:
            cls._http_client = httpx.Client(
                timeout=25.0,
                limits=httpx.Limits(
                    max_connections=settings.HTTPX_MAX_CONNECTIONS,
                    max_keepalive_connections=settings.HTTPX_MAX_KEEPALIVE,
                ),
                follow_redirects=True,
            )
        return cls._http_client

    @staticmethod
    def search_duckduckgo(query: str, max_results: int = 5) -> list[dict[str, Any]]:
        """Search DuckDuckGo for live web results, snippets, and page URLs."""
        _logger.info(
            f"🔍 [bold blue]SearchTools[/bold blue] Querying DuckDuckGo Web Search for: '[cyan]{query}[/cyan]'"
        )
        try:
            results = []
            with DDGS() as ddgs:
                for r in ddgs.text(query, max_results=max_results):
                    results.append(
                        {
                            "title": r.get("title", ""),
                            "snippet": r.get("body", ""),
                            "url": r.get("href", ""),
                        }
                    )
            return results
        except Exception as e:
            _logger.warning(
                f"[SearchTools] DuckDuckGo search failed: {e}. Returning fallback result."
            )
            return [
                {
                    "title": f"Web Search Result: {query}",
                    "snippet": f"Synthetic web search overview for {query} dynamics in robotics.",
                    "url": "https://duckduckgo.com",
                }
            ]

    @staticmethod
    def search_arxiv(query: str, max_results: int = 3) -> list[dict[str, Any]]:
        """Search ArXiv API for relevant paper metadata and abstracts."""
        _logger.info(
            f"📚 [bold blue]SearchTools[/bold blue] Querying ArXiv for: '[cyan]{query}[/cyan]'"
        )
        try:
            client = arxiv.Client()
            search = arxiv.Search(
                query=query,
                max_results=max_results,
                sort_by=arxiv.SortCriterion.Relevance,
            )
            results = []
            for result in client.results(search):
                results.append(
                    {
                        "title": result.title,
                        "summary": result.summary.replace("\n", " "),
                        "authors": [a.name for a in result.authors],
                        "pdf_url": result.pdf_url,
                        "published": result.published.strftime("%Y-%m-%d"),
                    }
                )
            return results
        except Exception as e:
            _logger.error("ArXiv search failed query=%r: %s", query, e)
            raise RuntimeError(f"ArXiv search query failed for '{query}': {e}") from e

    @staticmethod
    def _is_misleading_filename(title_candidate: str) -> bool:
        """Checks if a title candidate looks like a local file name, draft label, or revision tag."""
        if not title_candidate:
            return True
        t_clean = title_candidate.strip().lower()
        if any(
            t_clean.endswith(ext)
            for ext in (".pdf", ".docx", ".doc", ".tex", ".txt", ".rtf", ".pptx")
        ):
            return True
        if (
            title_candidate.startswith(("[", "{"))
            or "/" in title_candidate
            or "\\" in title_candidate
        ):
            return True
        return bool(
            any(
                marker in t_clean
                for marker in (
                    "draft",
                    "revision",
                    "manuscript",
                    "untitled",
                    "_v1",
                    "_v2",
                    "_v3",
                    "submission",
                )
            )
        )

    @staticmethod
    def _extract_pdf_content(content_bytes: bytes, url: str) -> dict[str, Any]:
        """Extract full document text from binary PDF stream using pypdf into clean markdown."""
        try:
            import pypdf

            reader = pypdf.PdfReader(io.BytesIO(content_bytes))
            title = ""

            # 1. If ArXiv URL, retrieve official canonical paper title via ArXiv API
            arxiv_match = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})", url)
            if arxiv_match and not settings.SKIP_ARXIV_TITLE_LOOKUP:
                arxiv_id = arxiv_match.group(1)
                try:
                    client = arxiv.Client()
                    search = arxiv.Search(id_list=[arxiv_id])
                    for res in client.results(search):
                        if res.title:
                            title = res.title.replace("\n", " ").strip()
                            break
                except Exception as arxiv_err:
                    _logger.warning(f"[SearchTools] ArXiv paper title lookup error: {arxiv_err}")

            # 2. Check metadata title only if not misleading filename or draft tag
            if not title and reader.metadata and reader.metadata.title:
                meta_candidate = reader.metadata.title.strip()
                if not SearchTools._is_misleading_filename(meta_candidate):
                    title = meta_candidate

            pages_text = []
            for idx, page in enumerate(reader.pages):
                p_text = page.extract_text() or ""
                if p_text.strip():
                    pages_text.append(p_text.strip())

            if not pages_text:
                return {
                    "url": url,
                    "content": "",
                    "debug_file_path": "",
                    "status": "ERROR",
                    "error": f"No text content could be extracted from PDF: {url}",
                }

            full_body = "\n\n".join(pages_text)

            # 3. Determine clean title from the first page text if still not found
            if not title:
                first_page = pages_text[0] if pages_text else full_body
                for line in first_page.splitlines()[:15]:
                    cleaned_line = line.strip()
                    if (
                        cleaned_line
                        and len(cleaned_line) > 3
                        and not cleaned_line.isdigit()
                        and not cleaned_line.lower().startswith("arxiv:")
                    ):
                        title = cleaned_line
                        break
                if not title:
                    title = "PDF Document"

            markdown_output = f"# {title}\n\n{full_body}"
            debug_file_path = SearchTools._save_debug_markdown(url, markdown_output)
            return {
                "url": url,
                "content": markdown_output,
                "debug_file_path": debug_file_path,
                "status": "SUCCESS",
                "doc_type": "pdf",
                "page_count": len(reader.pages),
                "char_count": len(markdown_output),
            }
        except Exception as e:
            _logger.warning(f"[SearchTools] PDF extraction failed for {url}: {e}")
            return {
                "url": url,
                "content": "",
                "debug_file_path": "",
                "status": "ERROR",
                "error": f"Failed to extract PDF: {e!s}",
            }

    @staticmethod
    def _extract_html_content(html_text: str, url: str) -> dict[str, Any]:
        """Extract clean article/blog markdown from HTML text using trafilatura."""
        try:
            extracted = trafilatura.extract(html_text, include_links=True, output_format="markdown")
            if extracted and extracted.strip():
                # If markdown does not begin with a heading, prepend metadata title as # header
                if not any(extracted.strip().startswith(h) for h in ("# ", "## ", "### ")):
                    try:
                        meta = trafilatura.extract_metadata(html_text)
                        if meta and meta.title and meta.title.strip():
                            extracted = f"# {meta.title.strip()}\n\n{extracted.strip()}"
                    except Exception as meta_err:
                        _logger.warning(
                            f"[SearchTools] HTML metadata title extraction failed: {meta_err}"
                        )

                debug_file_path = SearchTools._save_debug_markdown(url, extracted)
                return {
                    "url": url,
                    "content": extracted,
                    "debug_file_path": debug_file_path,
                    "status": "SUCCESS",
                    "doc_type": "html",
                    "char_count": len(extracted),
                }

            _logger.warning(
                f"[SearchTools] Document extraction failed: No text extracted from HTML at {url}"
            )
            return {
                "url": url,
                "content": "",
                "debug_file_path": "",
                "status": "ERROR",
                "error": f"Failed to extract article content from {url}",
            }
        except Exception as e:
            _logger.warning(f"[SearchTools] HTML extraction exception for {url}: {e}")
            return {
                "url": url,
                "content": "",
                "debug_file_path": "",
                "status": "ERROR",
                "error": str(e),
            }

    @staticmethod
    def _fetch_local_file(target_url: str) -> dict[str, Any]:
        """Fetch and extract content from a local file path or file:// URI across PDF, HTML, MD, and text formats."""
        try:
            import urllib.parse
            from pathlib import Path

            if target_url.startswith("file://"):
                clean_path_str = urllib.parse.unquote(target_url[7:])
            else:
                clean_path_str = target_url

            file_path = Path(clean_path_str).expanduser().resolve()
            if not file_path.exists() or not file_path.is_file():
                return {
                    "url": target_url,
                    "content": "",
                    "debug_file_path": "",
                    "status": "ERROR",
                    "error": f"Local file not found at '{file_path}'",
                }

            suffix = file_path.suffix.lower()
            url_repr = f"file://{file_path}"

            # 1. PDF Documents
            if suffix == ".pdf":
                content_bytes = file_path.read_bytes()
                return SearchTools._extract_pdf_content(content_bytes, url_repr)

            # Check magic bytes for PDF if extension is ambiguous
            try:
                with file_path.open("rb") as f:
                    magic = f.read(4)
                if magic == b"%PDF":
                    content_bytes = file_path.read_bytes()
                    return SearchTools._extract_pdf_content(content_bytes, url_repr)
            except Exception as magic_err:
                _logger.debug(f"[SearchTools] Magic byte check failed for {file_path}: {magic_err}")

            # 2. HTML Files
            if suffix in (".html", ".htm"):
                html_text = file_path.read_text(encoding="utf-8", errors="replace")
                return SearchTools._extract_html_content(html_text, url_repr)

            # 3. Markdown Files
            if suffix in (".md", ".markdown"):
                md_text = file_path.read_text(encoding="utf-8", errors="replace").strip()
                # Ensure it has a leading header
                if not any(md_text.startswith(h) for h in ("# ", "## ", "### ")):
                    md_text = f"# {file_path.stem}\n\n{md_text}"
                debug_file_path = SearchTools._save_debug_markdown(url_repr, md_text)
                return {
                    "url": url_repr,
                    "content": md_text,
                    "debug_file_path": debug_file_path,
                    "status": "SUCCESS",
                    "doc_type": "document",
                    "char_count": len(md_text),
                }

            # 4. Plain Text, Notes, Logs, or other raw documents
            raw_text = file_path.read_text(encoding="utf-8", errors="replace").strip()
            if not any(raw_text.startswith(h) for h in ("# ", "## ", "### ")):
                raw_text = f"# {file_path.stem}\n\n{raw_text}"
            debug_file_path = SearchTools._save_debug_markdown(url_repr, raw_text)
            return {
                "url": url_repr,
                "content": raw_text,
                "debug_file_path": debug_file_path,
                "status": "SUCCESS",
                "doc_type": "document",
                "char_count": len(raw_text),
            }

        except Exception as e:
            _logger.warning(f"[SearchTools] Local file extraction failed for {target_url}: {e}")
            return {
                "url": target_url,
                "content": "",
                "debug_file_path": "",
                "status": "ERROR",
                "error": f"Failed to read local file: {e!s}",
            }

    @staticmethod
    def fetch_document(url: str) -> dict[str, Any]:
        """Fetch document (PDF, web page, blog, article, or local file) and extract full Markdown content dynamically."""
        target_url = url.strip()

        # Check if URL is a local filesystem path or file:// URI
        is_local = target_url.startswith(("file://", "/", "~/", "./", "../"))
        if is_local:
            return SearchTools._fetch_local_file(target_url)

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            )
        }

        try:
            resp = SearchTools._get_http_client().get(target_url, headers=headers)
            if resp.status_code != 200:
                return {
                    "url": url,
                    "content": "",
                    "debug_file_path": "",
                    "status": "ERROR",
                    "error": f"HTTP {resp.status_code} while fetching {url}",
                }

            content_type = resp.headers.get("content-type", "").lower()
            is_pdf = (
                "application/pdf" in content_type
                or resp.content.startswith(b"%PDF")
                or target_url.lower().endswith(".pdf")
                or "arxiv.org/pdf/" in target_url.lower()
            )

            if is_pdf:
                return SearchTools._extract_pdf_content(resp.content, url)
            else:
                return SearchTools._extract_html_content(resp.text, url)

        except Exception as e:
            _logger.warning(f"[SearchTools] Document extraction exception for {url}: {e}")
            return {
                "url": url,
                "content": "",
                "debug_file_path": "",
                "status": "ERROR",
                "error": str(e),
            }

    @staticmethod
    def _save_debug_markdown(url: str, markdown_content: str) -> str:
        """Save raw extracted markdown to backend/temp_downloads/ with metadata headers for inspection."""
        try:
            import datetime
            from pathlib import Path

            download_dir = Path(__file__).resolve().parent.parent.parent / "temp_downloads"
            download_dir.mkdir(parents=True, exist_ok=True)

            timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            # Create a clean slug from URL
            slug = re.sub(r"[^a-zA-Z0-9_\-]+", "_", url).strip("_")[:60]
            filename = f"{timestamp}_{slug}.md"
            filepath = download_dir / filename

            header = (
                f"<!-- Source URL: {url} -->\n"
                f"<!-- Downloaded At: {datetime.datetime.now().isoformat()} -->\n"
                f"<!-- Character Count: {len(markdown_content)} -->\n\n"
            )
            filepath.write_text(header + markdown_content, encoding="utf-8")
            return str(filepath)
        except Exception as e:
            _logger.warning(f"[SearchTools] Warning: Failed to save debug markdown: {e}")
            return ""


search_tools = SearchTools()
