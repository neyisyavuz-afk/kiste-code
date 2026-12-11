"""pytest plugin for the hidden browser tests: Playwright's ``chromium.launch()`` starts an installed
Chrome/Chromium (``BENCH_CHROME``) instead of Playwright's own browser download.

Load with ``-p pytest_system_chrome`` and this directory on ``PYTHONPATH``. Each launch is a fresh
headless instance with a temporary profile, as with the bundled Chromium. Without ``BENCH_CHROME``,
or when a test names a ``channel``/``executable_path`` itself, nothing changes.
"""
import functools
import os


def pytest_configure(config):
    exe = os.environ.get('BENCH_CHROME')
    if not exe:
        return
    from playwright.sync_api import BrowserType

    launch = BrowserType.launch

    @functools.wraps(launch)
    def launch_system_chrome(self, *args, **kwargs):
        if self.name == 'chromium' and not kwargs.get('channel') and not kwargs.get('executable_path'):
            kwargs['executable_path'] = exe
        return launch(self, *args, **kwargs)

    BrowserType.launch = launch_system_chrome
