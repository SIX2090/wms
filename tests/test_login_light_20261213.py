"""桌面入场动画只增强现有登录页，表单和手机入口始终独立。"""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

APP = Path(__file__).resolve().parents[1] / "app"


def test_login_light_form_fallback():
    env = Environment(loader=FileSystemLoader(APP / "templates"), autoescape=True)
    html = env.get_template("login.html").render(
        config={}, csrf_token=lambda: "test-token", max_login_failures=lambda: 5,
        account_lock_minutes=lambda: 10, get_flashed_messages=lambda **kw: [("danger", "登录失败")],
        url_for=lambda endpoint, **kw: "/static/" + kw.get("filename", ""),
    )
    # 读屏名称跟随登录、锁定、提交状态文本，排除 CSS 装饰箭头。
    assert 'id="loginBtn" aria-labelledby="loginBtnText"' in html
    assert '<span id="loginBtnText">登录</span>' in html
    assert html.count('id="loginForm"') == 1
    assert 'name="csrf_token" value="test-token"' in html
    assert 'name="password"' in html and 'name="remember"' in html
    assert "登录失败" in html and 'name="next"' in html
    assert "/static/login/light.js" in html
    assert '<video src=' not in html and 'autoplay' not in html
    assert 'id="light-skip"' in html and 'id="light-sound"' in html
    assert '<noscript>' in html and '<select name="login_mode"' in html


def test_login_light_assets():
    assets = APP / "static" / "login"
    for name in ("light.css", "light.js", "warehouse.webp", "mark.webp", "intro.mp4", "idle.mp4"):
        assert (assets / name).stat().st_size > 500
    js = (assets / "light.js").read_text(encoding="utf-8")
    assert "prefers-reduced-motion" in js and "visibilitychange" in js
    assert "setTimeout" in js and "localStorage" in js
    assert ".reset(" not in js and "requestSubmit(" not in js
    assert "form.submit(" not in js and "fetch(" not in js
