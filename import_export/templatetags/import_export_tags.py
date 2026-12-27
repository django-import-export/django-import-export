import django
from diff_match_patch import diff_match_patch
from django import template

register = template.Library()


@register.simple_tag
def compare_values(value1, value2):
    dmp = diff_match_patch()
    diff = dmp.diff_main(value1, value2)
    dmp.diff_cleanupSemantic(diff)
    html = dmp.diff_prettyHtml(diff)
    return html


@register.simple_tag
def breadcrumbs_as_list():
    """Django 6.1 renders breadcrumbs as an <ol> and styles only ol.breadcrumbs."""
    # Remove this tag, and the <div> branch in admin/import_export/base.html,
    # when Django < 6.1 is no longer supported.
    return django.VERSION >= (6, 1)
