"""Filter recognizable bot callbacks at model-facing text boundaries only."""
import re

_BOT_CALLBACK = re.compile(
    r'(?:https?://)?open\.(?:feishu\.cn|larksuite\.com)/open-apis/bot/(?:v[0-9]+/)?hook/'
    r'[a-zA-Z0-9._~%?&=+-]+', re.IGNORECASE)


def redact_callbacks(text):
    # Keep absolute character offsets stable for paginated local_kb_read and nearby citations.
    def hide(match):
        note = '[已隐藏机器人回调地址]'
        return note.ljust(len(match[0]), '·')
    return _BOT_CALLBACK.sub(hide, text)
