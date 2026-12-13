from io import StringIO
from pathlib import Path
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from blog.markdown_import import import_markdown_article, parse_markdown_content
from blog.models import Article, Category


class MarkdownImportTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin_user = user_model.objects.create_superuser(
            username='md_admin',
            email='md_admin@example.com',
            password='Password123!',
        )
        self.normal_user = user_model.objects.create_user(
            username='md_user',
            email='md_user@example.com',
            password='Password123!',
            is_active=True,
        )

    def test_parse_front_matter_and_fallbacks(self):
        md_with_fm = (
            '---\n'
            'title: "Hello DjangoBlog"\n'
            'category: 技术随笔\n'
            'tags: [Python, Django]\n'
            'date: 2026-12-01 10:30:00\n'
            'status: draft\n'
            'show_toc: true\n'
            '---\n\n'
            '正文内容在这里。\n'
        )
        parsed = parse_markdown_content(md_with_fm, 'fallback.md')
        self.assertEqual(parsed.title, 'Hello DjangoBlog')
        self.assertEqual(parsed.category, '技术随笔')
        self.assertEqual(parsed.tags, ['Python', 'Django'])
        self.assertEqual(parsed.status, 'd')
        self.assertTrue(parsed.show_toc)
        self.assertEqual(parsed.pub_time.strftime('%Y-%m-%d %H:%M'), '2026-12-01 10:30')
        self.assertEqual(parsed.body.strip(), '正文内容在这里。')

        md_multiline_tags = (
            '---\n'
            'tags:\n'
            '  - 笔记\n'
            '  - Markdown\n'
            '---\n'
            '# 一级标题作为标题\n\n'
            '内容段。\n'
        )
        parsed_h1 = parse_markdown_content(md_multiline_tags, 'note.md')
        self.assertEqual(parsed_h1.title, '一级标题作为标题')
        self.assertEqual(parsed_h1.tags, ['笔记', 'Markdown'])

        parsed_stem = parse_markdown_content('没有标题的正文', 'my-first-post.md')
        self.assertEqual(parsed_stem.title, 'my-first-post')

    def test_import_create_skip_and_update(self):
        md_v1 = '---\ntitle: 测试导入文章\ncategory: 后端\ntags: [Django]\n---\n版本1正文'
        res1 = import_markdown_article(md_v1, 'a.md', author=self.admin_user)
        self.assertEqual(res1.action, 'created')
        self.assertEqual(res1.article.category.name, '后端')
        self.assertEqual(list(res1.article.tags.values_list('name', flat=True)), ['Django'])

        md_v2 = '---\ntitle: 测试导入文章\ntags: [Django, Python]\n---\n版本2正文'
        res_skip = import_markdown_article(md_v2, 'a.md', author=self.admin_user, update_existing=False)
        self.assertEqual(res_skip.action, 'skipped')
        res1.article.refresh_from_db()
        self.assertEqual(res1.article.body, '版本1正文')

        res_upd = import_markdown_article(md_v2, 'a.md', author=self.admin_user, update_existing=True)
        self.assertEqual(res_upd.action, 'updated')
        res1.article.refresh_from_db()
        self.assertEqual(res1.article.body, '版本2正文')
        self.assertEqual(res1.article.category.name, '后端')
        self.assertEqual(set(res1.article.tags.values_list('name', flat=True)), {'Django', 'Python'})

    def test_admin_import_md_view(self):
        self.client.force_login(self.admin_user)
        changelist_url = reverse('admin:blog_article_changelist')
        changelist_resp = self.client.get(changelist_url)
        self.assertEqual(changelist_resp.status_code, 200)
        import_url = reverse('admin:blog_article_import_md')
        self.assertContains(changelist_resp, import_url)

        get_resp = self.client.get(import_url)
        self.assertEqual(get_resp.status_code, 200)

        default_cat = Category.objects.create(name='默认测试分类')
        f1 = SimpleUploadedFile('first.md', '# 后台上传文章一\n\n内容一'.encode('utf-8'), content_type='text/markdown')
        f2 = SimpleUploadedFile(
            'second.md',
            '---\ntitle: 后台上传文章二\ntags: [TagA, TagB]\n---\n内容二'.encode('utf-8'),
            content_type='text/markdown',
        )

        post_resp = self.client.post(
            import_url,
            {
                'files': [f1, f2],
                'default_category': default_cat.pk,
                'default_status': 'p',
            },
            follow=True,
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertTrue(Article.objects.filter(title='后台上传文章一', category=default_cat).exists())
        self.assertTrue(Article.objects.filter(title='后台上传文章二', category=default_cat).exists())

    def test_admin_import_requires_superuser(self):
        self.client.force_login(self.normal_user)
        import_url = reverse('admin:blog_article_import_md')
        resp = self.client.get(import_url)
        self.assertEqual(resp.status_code, 302)

    def test_management_command_import_md(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sub = root / 'nested'
            sub.mkdir()
            (root / 'one.md').write_text('# 命令行文章一\n\n第一篇', encoding='utf-8')
            (sub / 'two.markdown').write_text('---\ntitle: 命令行文章二\nstatus: d\n---\n第二篇', encoding='utf-8')

            out = StringIO()
            call_command(
                'import_md',
                str(root),
                '--recursive',
                '--category',
                '命令行分类',
                '--author',
                self.admin_user.username,
                stdout=out,
            )
            output = out.getvalue()
            self.assertIn('created=2', output)
            a1 = Article.objects.get(title='命令行文章一')
            a2 = Article.objects.get(title='命令行文章二')
            self.assertEqual(a1.category.name, '命令行分类')
            self.assertEqual(a1.status, 'p')
            self.assertEqual(a2.status, 'd')
