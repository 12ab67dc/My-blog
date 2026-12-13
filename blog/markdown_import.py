from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
from typing import Iterable, Optional

from django.db import transaction

from .models import Article, Category, Tag


_FRONT_MATTER_RE = re.compile(r'\A---\s*\n(.*?)\n---\s*(?:\n|\Z)', re.DOTALL)
_H1_RE = re.compile(r'^\s*#\s+(.+?)\s*$', re.MULTILINE)


@dataclass
class ParsedMarkdown:
    """解析后的 Markdown 文档结构。"""
    title: str
    body: str
    category: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    pub_time: Optional[datetime] = None
    status: Optional[str] = None
    article_type: Optional[str] = None
    show_toc: Optional[bool] = None


@dataclass
class ImportResult:
    """单篇 Markdown 导入结果。"""
    filename: str
    title: str
    action: str  # 'created' | 'updated' | 'skipped'
    article: Optional[Article] = None


def decode_markdown_bytes(data: bytes) -> str:
    """将 Markdown 字节内容解码为文本（优先 UTF-8，回退 GBK）。"""
    for encoding in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError('无法识别文件编码，请使用 UTF-8 编码保存 .md 文件。')


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1].strip()
    return value


def _parse_list_value(raw: str) -> list[str]:
    raw = raw.strip()
    if raw.startswith('[') and raw.endswith(']'):
        raw = raw[1:-1]
    items = [_strip_quotes(item) for item in raw.split(',')]
    return [item for item in items if item]


def _parse_front_matter(fm_text: str) -> dict:
    """轻量解析 YAML 风格 Front Matter（无第三方依赖）。"""
    data: dict = {}
    current_list_key: Optional[str] = None

    for raw_line in fm_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue

        if line.startswith('- ') and current_list_key:
            item = _strip_quotes(line[2:])
            if item:
                data.setdefault(current_list_key, []).append(item)
            continue

        if ':' not in raw_line:
            current_list_key = None
            continue

        key, raw_val = raw_line.split(':', 1)
        key = key.strip().lower()
        val = raw_val.strip()

        if not val:
            data[key] = []
            current_list_key = key
            continue

        current_list_key = None
        if val.startswith('[') and val.endswith(']'):
            data[key] = _parse_list_value(val)
        else:
            data[key] = _strip_quotes(val)

    return data


def _parse_datetime(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    text = str(raw).strip()
    for fmt in (
        '%Y-%m-%d %H:%M:%S',
        '%Y-%m-%d %H:%M',
        '%Y/%m/%d %H:%M:%S',
        '%Y/%m/%d %H:%M',
        '%Y-%m-%d',
        '%Y/%m/%d',
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def _parse_bool(raw) -> Optional[bool]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    val = str(raw).strip().lower()
    if val in ('true', 'yes', '1', 'on'):
        return True
    if val in ('false', 'no', '0', 'off'):
        return False
    return None


def _normalize_status(raw) -> Optional[str]:
    if not raw:
        return None
    val = str(raw).strip().lower()
    if val in ('p', 'publish', 'published', 'public'):
        return 'p'
    if val in ('d', 'draft'):
        return 'd'
    return None


def _normalize_type(raw) -> Optional[str]:
    if not raw:
        return None
    val = str(raw).strip().lower()
    if val in ('a', 'article', 'post'):
        return 'a'
    if val in ('p', 'page'):
        return 'p'
    return None


def parse_markdown_content(raw_text: str, filename: str) -> ParsedMarkdown:
    """解析 Markdown 文本及可选 Front Matter。"""
    text = raw_text.lstrip('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    meta: dict = {}
    body = text

    fm_match = _FRONT_MATTER_RE.match(text)
    if fm_match:
        meta = _parse_front_matter(fm_match.group(1))
        body = text[fm_match.end():]

    title = meta.get('title')
    if isinstance(title, list):
        title = title[0] if title else ''
    title = str(title).strip() if title else ''

    if not title:
        h1_match = _H1_RE.search(body)
        if h1_match:
            title = h1_match.group(1).strip()

    if not title:
        title = Path(filename).stem.strip() or 'Untitled'

    title = title[:200]

    raw_cat = meta.get('category') or meta.get('categories')
    if isinstance(raw_cat, list):
        category = raw_cat[0] if raw_cat else None
    else:
        category = str(raw_cat).strip() if raw_cat else None

    raw_tags = meta.get('tags') or meta.get('tag')
    if isinstance(raw_tags, list):
        tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    elif isinstance(raw_tags, str) and raw_tags.strip():
        tags = _parse_list_value(raw_tags)
    else:
        tags = []

    return ParsedMarkdown(
        title=title,
        body=body.lstrip('\n'),
        category=category[:30] if category else None,
        tags=[t[:30] for t in tags if t[:30]],
        pub_time=_parse_datetime(meta.get('pub_time') or meta.get('date')),
        status=_normalize_status(meta.get('status')),
        article_type=_normalize_type(meta.get('type')),
        show_toc=_parse_bool(meta.get('show_toc') if 'show_toc' in meta else meta.get('toc')),
    )


def _resolve_category(category_name: Optional[str], default_category: Optional[Category]) -> Category:
    if category_name:
        category, _ = Category.objects.get_or_create(name=category_name[:30])
        return category
    if default_category is not None:
        return default_category
    category, _ = Category.objects.get_or_create(name='未分类')
    return category


def _apply_tags(article: Article, tag_names: Iterable[str]) -> None:
    tag_objs = [Tag.objects.get_or_create(name=name[:30])[0] for name in tag_names]
    if tag_objs:
        article.tags.set(tag_objs)


@transaction.atomic
def import_markdown_article(
    raw_text: str,
    filename: str,
    *,
    author,
    default_category: Optional[Category] = None,
    default_status: str = 'p',
    update_existing: bool = False,
) -> ImportResult:
    """将单篇 Markdown 导入为 Article（支持新建或按标题覆盖更新）。"""
    parsed = parse_markdown_content(raw_text, filename)
    status = parsed.status or default_status
    article_type = parsed.article_type or 'a'

    existing = Article.objects.filter(title=parsed.title).first()
    if existing:
        if not update_existing:
            return ImportResult(
                filename=filename,
                title=parsed.title,
                action='skipped',
                article=existing,
            )
        if parsed.category or default_category is not None:
            existing.category = _resolve_category(parsed.category, default_category)
        existing.body = parsed.body
        existing.status = status
        existing.type = article_type
        if parsed.show_toc is not None:
            existing.show_toc = parsed.show_toc
        if parsed.pub_time is not None:
            existing.pub_time = parsed.pub_time
        existing.save()
        if parsed.tags:
            _apply_tags(existing, parsed.tags)
        return ImportResult(
            filename=filename,
            title=parsed.title,
            action='updated',
            article=existing,
        )

    category = _resolve_category(parsed.category, default_category)

    create_kwargs = {
        'title': parsed.title,
        'body': parsed.body,
        'author': author,
        'category': category,
        'status': status,
        'type': article_type,
        'show_toc': parsed.show_toc if parsed.show_toc is not None else False,
    }
    if parsed.pub_time is not None:
        create_kwargs['pub_time'] = parsed.pub_time

    article = Article.objects.create(**create_kwargs)
    if parsed.tags:
        _apply_tags(article, parsed.tags)
    return ImportResult(
        filename=filename,
        title=parsed.title,
        action='created',
        article=article,
    )
