"""結果のブザー（F-07, Q-08: PC のスピーカー）。画面を止めないよう別スレッドで鳴らす。"""

from __future__ import annotations

import sys
import threading
import time


def _beep(freq: int, ms: int) -> None:
    if sys.platform == "win32":
        import winsound
        try:
            winsound.Beep(freq, ms)
            return
        except RuntimeError:
            pass
        winsound.MessageBeep()
    else:
        sys.stdout.write("\a")
        sys.stdout.flush()
        time.sleep(ms / 1000)


def _play(pattern: list[tuple[int, int, int]]) -> None:
    for freq, ms, gap in pattern:
        _beep(freq, ms)
        time.sleep(gap / 1000)


def beep_ok() -> None:
    """短いブザー 1 回。"""
    threading.Thread(target=_play, args=([(2000, 200, 0)],), daemon=True).start()


def beep_ng() -> None:
    """長いブザー 3 回。"""
    threading.Thread(target=_play, args=([(1000, 800, 300)] * 3,), daemon=True).start()
