import pytest


@pytest.fixture(scope="package", autouse=True)
def _collect_on_the_main_thread(qapp):
    """As in the program: garbage is collected on the main thread only (a worker can freeze Qt)."""
    from easyebl.gui.maingc import MainThreadGC

    g = MainThreadGC()
    yield g
    g.stop()
