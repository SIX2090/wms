"""测试分享历史清理服务。临时目录由夹具提供，不访问微信或实际分享路径。"""
import pytest

import app as wms
from services.wechat_share_cleanup import CleanupChanged, cleanup_share_history, preview_share_cleanup
from tests.test_round26_input_http import http_case
from tests.test_wechat_share_cleanup import cleanup_case


@pytest.mark.parametrize('images_requested,unavailable', [(False, False), (True, False), (True, True)])
def test_cleanup_uses_directory_after_commit_only(cleanup_case, images_requested, unavailable):
    _, images, state = cleanup_case
    before = state()
    observed = []

    def image_directory():
        observed.append(wms.WechatShareLog.query.count())
        if unavailable:
            raise OSError('synthetic directory unavailable')
        return images

    with wms.app.app_context():
        actor = wms.User.query.filter_by(username='QA27-admin').one().id
        plan = preview_share_cleanup(90, images_requested, actor)
        with pytest.raises(CleanupChanged):
            cleanup_share_history(90, images_requested, actor + 1, plan['preview_token'],
                                  get_output_dir=image_directory)
        assert observed == []
        assert wms.WechatShareLog.query.count() == 8
        result = cleanup_share_history(90, images_requested, actor, plan['preview_token'],
                                       get_output_dir=image_directory)
        assert result['deleted'] == 3
        assert wms.WechatShareLog.query.count() == 5
        assert observed == ([5] if images_requested else [])
        assert result['images_failed'] == (3 if unavailable else 0)
        if images_requested and not unavailable:
            # Windows 隔离令牌可能无法核实父目录是否重解析点，此时必须全部保留。
            try:
                for parent in (images / '1.png').parents:
                    parent.stat()
            except PermissionError as exc:
                assert getattr(exc, 'winerror', None) == 5
                assert (result['images_deleted'], result['images_skipped']) == (0, 3)
                assert all((images / f'{i}.png').is_file() for i in (1, 2, 3))
            else:
                assert (result['images_deleted'], result['images_skipped']) == (2, 1)
                assert not (images / '1.png').exists()
                assert (images / '2.png').is_file()
                assert not (images / '3.png').exists()
        assert len(list(images.glob('*.png'))) == 8 - result['images_deleted']
        for image_id in (4, 5, 6, 7, 8):
            assert (images / f'{image_id}.png').is_file()
    assert state() == before
