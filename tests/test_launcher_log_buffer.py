"""Spec §5: log_buffer 多线程不丢行、tail 截取、ANSI 去除、subscribe。"""

import subprocess
import sys
import threading

from launcher.core.log_buffer import LogBuffer, strip_ansi


def test_multithread_no_loss():
    buf = LogBuffer(maxlen=2000)

    def writer(offset: int) -> None:
        for i in range(500):
            buf._append(f"{offset}-{i}")

    threads = [threading.Thread(target=writer, args=(n * 500,)) for n in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    lines = buf.lines(2000)
    assert len(lines) == 1000
    assert len(set(lines)) == 1000


def test_tail_and_maxlen():
    buf = LogBuffer(maxlen=10)
    for i in range(20):
        buf._append(str(i))
    assert buf.lines(3) == ["17", "18", "19"]
    assert buf.lines(0) == [str(i) for i in range(10, 20)]
    assert len(buf.lines()) == 10  # 默认 tail=200 仍受 maxlen 限制


def test_strip_ansi():
    assert strip_ansi("\x1b[31mred\x1b[0m") == "red"
    assert strip_ansi("\x1b[1;32mOK\x1b[m") == "OK"
    assert strip_ansi("plain") == "plain"


def test_attach_streams_and_subscribes():
    code = (
        "import sys\n"
        "for i in range(20):\n"
        "    print('\\x1b[31mline%d\\x1b[0m' % i, flush=True)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    seen: list[str] = []
    buf = LogBuffer()
    buf.subscribe(seen.append)
    buf.attach(proc)
    assert proc.wait(timeout=10) == 0
    buf._threads[0].join(timeout=5)

    lines = buf.lines(2000)
    assert len(lines) == 20
    assert lines[0] == "line0"
    assert all("\x1b" not in line for line in lines)
    assert seen == lines


def test_subscriber_exception_isolated():
    buf = LogBuffer()

    def bad(_line: str) -> None:
        raise RuntimeError("boom")

    good: list[str] = []
    buf.subscribe(bad)
    buf.subscribe(good.append)
    buf._append("x")
    assert good == ["x"]


def test_attach_prunes_finished_threads():
    """每次启动服务都会 attach：已结束的读取线程必须清掉，不能只增不减。"""
    buf = LogBuffer()
    for _ in range(3):
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", "print('x', flush=True)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        buf.attach(proc)
        assert proc.wait(timeout=10) == 0
        buf._threads[-1].join(timeout=5)
    assert len(buf._threads) == 1
