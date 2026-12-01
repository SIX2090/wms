"""Bind document list URL helpers for isolated Jinja template tests."""
from types import SimpleNamespace
from urllib.parse import urlsplit

from jinja2 import pass_context

from services.document_detail import document_list_return


def bind_list_navigation(env, context=None):
    default_request = SimpleNamespace(path='/', full_path='/', args={})

    @pass_context
    def filtered_detail_url(render_context, endpoint, **values):
        request = render_context.get('request') or context or default_request
        source = document_list_return(
            getattr(request, 'full_path', '/'), (getattr(request, 'path', '/'),)
        )
        if source and '?' in source:
            values['from_list'] = source
        return render_context['url_for'](endpoint, **values)

    @pass_context
    def filtered_list_return(render_context, default_url):
        request = render_context.get('request') or context or default_request
        allowed = (urlsplit(default_url).path,)
        return document_list_return(request.args.get('from_list'), allowed) or default_url

    env.globals.update(filtered_detail_url=filtered_detail_url, filtered_list_return=filtered_list_return)
