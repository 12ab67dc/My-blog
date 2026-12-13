from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

# Register your models here.
from .markdown_import import decode_markdown_bytes, import_markdown_article
from .models import Article, Category, Tag, Links, SideBar, BlogSettings


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault(
            'widget',
            MultipleFileInput(attrs={'accept': '.md,.markdown,text/markdown'}),
        )
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            return [single_file_clean(d, initial) for d in data]
        return [single_file_clean(data, initial)]


class MarkdownImportForm(forms.Form):
    files = MultipleFileField(
        label='Markdown 文件',
        help_text='支持选择一个或多个 .md / .markdown 文件（UTF-8 编码），可自动解析 Front Matter（title、category、tags、date、status、show_toc）。',
    )
    default_category = forms.ModelChoiceField(
        label='默认分类',
        queryset=Category.objects.all(),
        required=False,
        help_text='当文件未在 Front Matter 中指定 category 时使用；留空则自动归入“未分类”。',
    )
    default_status = forms.ChoiceField(
        label='默认发布状态',
        choices=Article.STATUS_CHOICES,
        initial='p',
        help_text='当文件未在 Front Matter 中指定 status 时使用。',
    )
    update_existing = forms.BooleanField(
        label='覆盖同名文章',
        required=False,
        initial=False,
        help_text='勾选后，若已存在相同标题的文章，则更新其正文和属性；否则跳过同名文章。',
    )


class ArticleForm(forms.ModelForm):
    # body = forms.CharField(widget=AdminPagedownWidget())

    class Meta:
        model = Article
        fields = '__all__'


def makr_article_publish(modeladmin, request, queryset):
    queryset.update(status='p')


def draft_article(modeladmin, request, queryset):
    queryset.update(status='d')


def close_article_commentstatus(modeladmin, request, queryset):
    queryset.update(comment_status='c')


def open_article_commentstatus(modeladmin, request, queryset):
    queryset.update(comment_status='o')


makr_article_publish.short_description = _('Publish selected articles')
draft_article.short_description = _('Draft selected articles')
close_article_commentstatus.short_description = _('Close article comments')
open_article_commentstatus.short_description = _('Open article comments')


class ArticlelAdmin(admin.ModelAdmin):
    change_list_template = 'admin/blog/article/change_list.html'
    list_per_page = 20
    search_fields = ('body', 'title')
    form = ArticleForm
    list_display = (
        'id',
        'title',
        'author',
        'link_to_category',
        'creation_time',
        'views',
        'status',
        'type',
        'article_order')
    list_display_links = ('id', 'title')
    list_filter = ('status', 'type', 'category')
    date_hierarchy = 'creation_time'
    filter_horizontal = ('tags',)
    exclude = ('creation_time', 'last_modify_time')
    view_on_site = True
    actions = [
        makr_article_publish,
        draft_article,
        close_article_commentstatus,
        open_article_commentstatus]
    raw_id_fields = ('author', 'category',)

    def link_to_category(self, obj):
        info = (obj.category._meta.app_label, obj.category._meta.model_name)
        link = reverse('admin:%s_%s_change' % info, args=(obj.category.id,))
        return format_html(u'<a href="%s">%s</a>' % (link, obj.category.name))

    link_to_category.short_description = _('category')

    def get_form(self, request, obj=None, **kwargs):
        form = super(ArticlelAdmin, self).get_form(request, obj, **kwargs)
        form.base_fields['author'].queryset = get_user_model(
        ).objects.filter(is_superuser=True)
        return form

    def save_model(self, request, obj, form, change):
        super(ArticlelAdmin, self).save_model(request, obj, form, change)

    def get_view_on_site_url(self, obj=None):
        if obj:
            url = obj.get_full_url()
            return url
        else:
            from djangoblog.utils import get_current_site
            site = get_current_site().domain
            return site

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'import-md/',
                self.admin_site.admin_view(self.import_md_view),
                name='blog_article_import_md',
            ),
        ]
        return custom_urls + urls

    def import_md_view(self, request):
        if not self.has_add_permission(request):
            raise PermissionDenied

        if request.method == 'POST':
            form = MarkdownImportForm(request.POST, request.FILES)
            if form.is_valid():
                counts = {'created': 0, 'updated': 0, 'skipped': 0}
                errors = []
                default_category = form.cleaned_data['default_category']
                default_status = form.cleaned_data['default_status']
                update_existing = form.cleaned_data['update_existing']

                for uploaded in form.cleaned_data['files']:
                    if not uploaded.name.lower().endswith(('.md', '.markdown')):
                        errors.append(f'{uploaded.name}: 仅支持 .md 或 .markdown 文件')
                        continue
                    try:
                        text = decode_markdown_bytes(uploaded.read())
                        result = import_markdown_article(
                            text,
                            uploaded.name,
                            author=request.user,
                            default_category=default_category,
                            default_status=default_status,
                            update_existing=update_existing,
                        )
                        counts[result.action] += 1
                    except Exception as exc:
                        errors.append(f'{uploaded.name}: {exc}')

                if counts['created'] or counts['updated']:
                    from djangoblog.utils import cache
                    cache.clear()

                if any(counts.values()):
                    self.message_user(
                        request,
                        f"导入完成：新增 {counts['created']} 篇，更新 {counts['updated']} 篇，跳过 {counts['skipped']} 篇。",
                        level=messages.SUCCESS,
                    )
                for err in errors:
                    self.message_user(request, err, level=messages.ERROR)

                if not errors:
                    return redirect('admin:blog_article_changelist')
        else:
            form = MarkdownImportForm()

        context = {
            **self.admin_site.each_context(request),
            'opts': self.model._meta,
            'title': '导入 Markdown 文章',
            'form': form,
        }
        return render(request, 'admin/blog/article/import_md.html', context)


class TagAdmin(admin.ModelAdmin):
    exclude = ('slug', 'last_mod_time', 'creation_time')


class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'parent_category', 'index')
    exclude = ('slug', 'last_mod_time', 'creation_time')


class LinksAdmin(admin.ModelAdmin):
    exclude = ('last_mod_time', 'creation_time')


class SideBarAdmin(admin.ModelAdmin):
    list_display = ('name', 'content', 'is_enable', 'sequence')
    exclude = ('last_mod_time', 'creation_time')


class BlogSettingsAdmin(admin.ModelAdmin):
    """单例配置Admin - 直接跳转到编辑页面"""

    def has_add_permission(self, request):
        """如果已经存在配置，则禁止添加"""
        return not BlogSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        """禁止删除配置"""
        return False

    def changelist_view(self, request, extra_context=None):
        """列表页直接跳转到编辑页面"""
        from django.http import HttpResponseRedirect
        obj = BlogSettings.objects.first()
        if obj:
            return HttpResponseRedirect(
                reverse('admin:blog_blogsettings_change', args=[obj.pk])
            )
        # 如果不存在配置，跳转到添加页面
        return HttpResponseRedirect(
            reverse('admin:blog_blogsettings_add')
        )

    def save_model(self, request, obj, form, change):
        """保存设置时清除缓存"""
        super().save_model(request, obj, form, change)
        # 确保缓存被清除
        from djangoblog.utils import cache
        cache.clear()
        self.message_user(request, '设置已保存，缓存已清除')
