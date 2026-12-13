from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from blog.markdown_import import decode_markdown_bytes, import_markdown_article
from blog.models import Category
from djangoblog.utils import cache


class Command(BaseCommand):
    help = 'Import one or more Markdown (.md) files as blog articles.'

    def add_arguments(self, parser):
        parser.add_argument(
            'paths',
            nargs='+',
            help='Markdown file paths or directories containing .md files.',
        )
        parser.add_argument(
            '--author',
            dest='author',
            default=None,
            help='Username of the article author (defaults to the first superuser).',
        )
        parser.add_argument(
            '--category',
            dest='category',
            default=None,
            help='Default category name when Front Matter does not specify one.',
        )
        parser.add_argument(
            '--status',
            dest='status',
            choices=['p', 'd'],
            default='p',
            help='Default article status: p (Published) or d (Draft).',
        )
        parser.add_argument(
            '--update',
            action='store_true',
            help='Update existing articles if an article with the same title already exists.',
        )
        parser.add_argument(
            '--recursive',
            action='store_true',
            help='Recursively scan subdirectories when a directory path is given.',
        )

    def _resolve_author(self, username):
        user_model = get_user_model()
        if username:
            user = user_model.objects.filter(username=username).first()
            if not user:
                raise CommandError(f'Author user not found: {username}')
            return user
        user = user_model.objects.filter(is_superuser=True).order_by('id').first()
        if not user:
            user = user_model.objects.order_by('id').first()
        if not user:
            raise CommandError('No user found in database. Create a user or superuser first.')
        return user

    def _collect_files(self, raw_paths, recursive):
        files = []
        seen = set()
        for raw in raw_paths:
            target = Path(raw)
            if not target.exists():
                raise CommandError(f'Path does not exist: {raw}')
            if target.is_file():
                resolved = target.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(target)
                continue
            pattern = '**/*' if recursive else '*'
            for item in sorted(target.glob(pattern)):
                if item.is_file() and item.suffix.lower() in ('.md', '.markdown'):
                    resolved = item.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        files.append(item)
        return files

    def handle(self, *args, **options):
        author = self._resolve_author(options['author'])
        default_category = None
        if options['category']:
            default_category, _ = Category.objects.get_or_create(name=options['category'][:30])

        files = self._collect_files(options['paths'], options['recursive'])
        if not files:
            raise CommandError('No Markdown (.md / .markdown) files found.')

        counts = {'created': 0, 'updated': 0, 'skipped': 0, 'failed': 0}
        for file_path in files:
            try:
                text = decode_markdown_bytes(file_path.read_bytes())
                result = import_markdown_article(
                    text,
                    file_path.name,
                    author=author,
                    default_category=default_category,
                    default_status=options['status'],
                    update_existing=options['update'],
                )
                counts[result.action] += 1
                self.stdout.write(f'[{result.action.upper()}] {file_path.name} -> {result.title}')
            except Exception as exc:
                counts['failed'] += 1
                self.stderr.write(self.style.ERROR(f'[FAILED] {file_path.name}: {exc}'))

        if counts['created'] or counts['updated']:
            cache.clear()

        summary = (
            f"Import finished: created={counts['created']}, "
            f"updated={counts['updated']}, skipped={counts['skipped']}, failed={counts['failed']}"
        )
        self.stdout.write(self.style.SUCCESS(summary))
