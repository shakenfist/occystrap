"""Tests for interactive and log-based layer progress."""

import io
from types import SimpleNamespace
from unittest import mock

import testtools

from occystrap import progress


class TestLayerProgress(testtools.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.stderr = mock.Mock(spec=io.StringIO)
        self.stderr.isatty.return_value = False
        self.now = 100.0
        self.log = mock.Mock(spec=['info', 'debug'])
        self.tqdm = mock.Mock()
        self.redirect = mock.MagicMock()
        patches = mock.patch.multiple(
            progress,
            sys=SimpleNamespace(stderr=self.stderr),
            time=SimpleNamespace(time=lambda: self.now),
            LOG=self.log,
            tqdm=self.tqdm,
            logging_redirect_tqdm=self.redirect,
        )
        patches.start()
        self.addCleanup(patches.stop)

    def test_non_tty_logs_accumulated_progress_at_each_interval(self) -> None:
        starting = mock.call('Layers: starting (8 layers)')
        first_update = mock.call('Layers: 3/8 layers (37%)')
        second_update = mock.call('Layers: 6/8 layers (75%)')

        with progress.LayerProgress(total=8, desc='Layers', unit='layers') as layers:
            self.now += 29.0
            layers.update()
            self.assertEqual(self.log.info.call_args_list, [starting])

            self.now += 1.0
            layers.update(2)
            self.assertEqual(self.log.info.call_args_list, [starting, first_update])

            self.now += 29.0
            layers.update(2)
            self.assertEqual(self.log.info.call_args_list, [starting, first_update])

            self.now += 1.0
            layers.update()
            self.assertEqual(self.log.info.call_args_list, [starting, first_update, second_update])

        self.tqdm.assert_not_called()
        self.log.debug.assert_not_called()

    def test_non_tty_logs_byte_progress_at_debug_without_a_total(self) -> None:
        with progress.LayerProgress(desc='Blob', unit='B', log_level='debug') as blob:
            self.now += 30.0
            blob.update(128)

        self.assertEqual(self.log.debug.call_args_list, [
            mock.call('Blob: starting'),
            mock.call('Blob: 128 B'),
        ])
        self.log.info.assert_not_called()
        self.tqdm.assert_not_called()

    def test_tty_uses_tqdm_and_closes_only_once(self) -> None:
        self.stderr.isatty.return_value = True

        with progress.LayerProgress(total=10, desc='Blob', unit='B', unit_scale=True, position=1) as blob:
            self.now += 30.0
            blob.update(4)

        self.tqdm.assert_called_once_with(
            total=10, desc='Blob', unit='B', unit_scale=True, position=1,
            file=self.stderr, leave=True,
        )
        bar = self.tqdm.return_value
        bar.update.assert_called_once_with(4)
        bar.close.assert_called_once_with()
        blob.close()
        bar.close.assert_called_once_with()
        self.log.info.assert_not_called()
        self.log.debug.assert_not_called()

    def test_tty_context_closes_the_bar_on_error(self) -> None:
        self.stderr.isatty.return_value = True

        with self.assertRaisesRegex(RuntimeError, 'download failed'):
            with progress.LayerProgress(desc='Blob'):
                raise RuntimeError('download failed')

        self.tqdm.assert_called_once()
        self.tqdm.return_value.close.assert_called_once_with()

    def test_redirect_logging_uses_tqdm_on_tty(self) -> None:
        self.stderr.isatty.return_value = True

        with progress.redirect_logging():
            pass

        self.redirect.assert_called_once_with()
        self.redirect.return_value.__enter__.assert_called_once_with()
        self.redirect.return_value.__exit__.assert_called_once_with(None, None, None)

    def test_redirect_logging_is_a_no_op_without_a_tty(self) -> None:
        with self.assertRaisesRegex(RuntimeError, 'download failed'):
            with progress.redirect_logging():
                raise RuntimeError('download failed')

        self.redirect.assert_not_called()
