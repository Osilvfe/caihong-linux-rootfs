#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
import importlib.machinery
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch


PROJECT = Path(__file__).resolve().parents[1]
WORKSPACE = PROJECT.parent
SOURCE = PROJECT / 'rootfs/archlinuxarm/usr/local/sbin/caihong-keyboard-bt'
MAC = '7C:6C:F0:B7:37:8D'

loader = importlib.machinery.SourceFileLoader('default_keyboard_bt', str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
keyboard_bt = importlib.util.module_from_spec(spec)
loader.exec_module(keyboard_bt)


def result(stdout, returncode=0):
    return subprocess.CompletedProcess(['bluetoothctl'], returncode, stdout, '')


class KeyboardBluetoothTests(unittest.TestCase):
    def setUp(self):
        output = WORKSPACE / 'build/caihong-keyboard-bt-tests'
        output.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=output)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_save_and_load_address(self):
        run_dir = self.root / 'run'
        persist_dir = self.root / 'persist'
        with patch.multiple(keyboard_bt, RUN_DIR=run_dir,
                            RUN_ADDR=run_dir / 'addr',
                            PERSIST_DIR=persist_dir,
                            PERSIST_ADDR=persist_dir / 'addr'):
            keyboard_bt.save_addr(MAC)
            self.assertEqual((run_dir / 'addr').read_text().strip(), MAC)
            self.assertEqual((persist_dir / 'addr').read_text().strip(), MAC)
            (run_dir / 'addr').unlink()
            self.assertEqual(keyboard_bt.load_addr(), MAC)
            (persist_dir / 'addr').write_text('not-a-mac\n')
            (run_dir / 'addr').unlink(missing_ok=True)
            self.assertIsNone(keyboard_bt.load_addr())

    def test_read_pogo_attributes(self):
        devices = self.root / 'serial'
        device = devices / 'serial1-0'
        device.mkdir(parents=True)
        (device / 'attached').write_text('1\n')
        (device / 'bdaddr').write_text('7c:6c:f0:b7:37:8d\n')
        other = devices / 'serial0'
        other.mkdir()
        (other / 'attached').write_text('1\n')
        with patch.object(keyboard_bt, 'SERIAL_DEVICES', devices):
            found = keyboard_bt.find_pogo_device()
            self.assertEqual(found, device)
            self.assertTrue(keyboard_bt.read_attached(found))
            self.assertEqual(keyboard_bt.read_bdaddr(found), MAC)
            self.assertTrue(keyboard_bt.keyboard_attached())
            (device / 'bdaddr').write_text('zz:37:b7:f0:6c:7c\n')
            self.assertIsNone(keyboard_bt.read_bdaddr(found))
            (device / 'attached').write_text('0\n')
            self.assertFalse(keyboard_bt.keyboard_attached())

    def _fake_hid_tree(self, dev_id='0005:22D9:3869.000C'):
        hid = self.root / 'hid'
        devices = hid / 'devices'
        dev = devices / dev_id
        dev.mkdir(parents=True)
        driver = hid / 'drivers' / 'hid-multitouch'
        driver.mkdir(parents=True)
        (driver / 'unbind').write_text('')
        probe = hid / 'drivers_probe'
        probe.write_text('')
        (dev / 'driver').symlink_to(driver)
        patches = (
            patch.object(keyboard_bt, 'HID_DEVICES', devices),
            patch.object(keyboard_bt, 'HID_DRIVERS', hid / 'drivers'),
            patch.object(keyboard_bt, 'HID_PROBE', probe),
        )
        return dev, driver, patches

    def test_unbind_keyboard_hid_keeps_link_uses_pogo_only(self):
        dev, driver, patches = self._fake_hid_tree()
        with patches[0], patches[1], patches[2]:
            self.assertTrue(keyboard_bt.keyboard_hid_ready())
            self.assertTrue(keyboard_bt.unbind_keyboard_hid())
            self.assertEqual((driver / 'unbind').read_text().strip(), dev.name)
            (dev / 'driver').unlink()
            self.assertFalse(keyboard_bt.keyboard_hid_ready())
            self.assertFalse(keyboard_bt.unbind_keyboard_hid())

    def test_bind_keyboard_hid_restores_bluetooth_input(self):
        dev, driver, patches = self._fake_hid_tree()
        (dev / 'driver').unlink()
        probe = self.root / 'hid' / 'drivers_probe'
        with patches[0], patches[1], patches[2]:
            self.assertFalse(keyboard_bt.keyboard_hid_ready())
            self.assertTrue(keyboard_bt.bind_keyboard_hid())
            self.assertEqual(probe.read_text().strip(), dev.name)
            # once bound again nothing is left to do
            (dev / 'driver').symlink_to(driver)
            self.assertFalse(keyboard_bt.bind_keyboard_hid())
            self.assertTrue(keyboard_bt.keyboard_hid_ready())

    def test_pair_and_connect_unblocks_scans_then_connects(self):
        state = {'blocked': True, 'connected': False}

        def fake_info(mac):
            blocked = 'yes' if state['blocked'] else 'no'
            connected = 'yes' if state['connected'] else 'no'
            return f'Device {mac}\n\tBlocked: {blocked}\n\tConnected: {connected}\n'

        def fake_btctl(*args, timeout=10):
            if args[0] == 'unblock':
                state['blocked'] = False
            elif args[0] == 'connect':
                state['connected'] = True
            return result('')

        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', side_effect=fake_info), \
                patch.object(keyboard_bt, 'link_ready', return_value=True), \
                patch.object(keyboard_bt, 'scan_for_keyboard', return_value=True) as scan, \
                patch.object(keyboard_bt, 'btctl', side_effect=fake_btctl) as btctl, \
                patch.object(keyboard_bt.time, 'sleep'):
            keyboard_bt.pair_and_connect(MAC)
        btctl.assert_any_call('unblock', MAC, timeout=8)
        btctl.assert_any_call('connect', MAC, timeout=15)
        scan.assert_called_once()

    def test_pair_and_connect_skips_when_reattached(self):
        with patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'btctl') as btctl:
            keyboard_bt.pair_and_connect(MAC)
        btctl.assert_not_called()

    def test_pair_and_connect_ignores_link_without_hid_device(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tConnected: yes\n'
        clock = {'now': 0.0}

        def slow_link_ready(mac, timeout=6.0):
            # an incomplete link (no HOG HID device) takes the full timeout
            clock['now'] += timeout
            return False

        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'link_ready', side_effect=slow_link_ready), \
                patch.object(keyboard_bt, 'btctl') as btctl, \
                patch.object(keyboard_bt.time, 'sleep'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']):
            keyboard_bt.pair_and_connect(MAC, window=20.0)
        btctl.assert_not_called()

    def test_connect_now_reports_pending_attempt(self):
        info = f'Device {MAC}\n\tBlocked: no\n\tConnected: no\n'
        pending = result('Failed to connect: org.bluez.Error.InProgress In Progress\n', 1)
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'link_ready', return_value=False), \
                patch.object(keyboard_bt, 'btctl', return_value=pending) as btctl:
            self.assertEqual(keyboard_bt.connect_now(MAC), 'in-progress')
        btctl.assert_called_once_with('connect', MAC, timeout=15)

    def test_connect_now_reports_connected(self):
        info = f'Device {MAC}\n\tBlocked: no\n\tConnected: yes\n'
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'link_ready', return_value=True), \
                patch.object(keyboard_bt, 'btctl', return_value=result('')) as btctl:
            self.assertEqual(keyboard_bt.connect_now(MAC), 'connected')
        btctl.assert_called_once_with('connect', MAC, timeout=15)

    def test_connect_now_reports_plain_failure(self):
        info = f'Device {MAC}\n\tBlocked: no\n\tConnected: no\n'
        failed = result('Failed to connect: org.bluez.Error.Failed le-connection-abort-by-local\n', 1)
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'link_ready', return_value=False), \
                patch.object(keyboard_bt, 'btctl', return_value=failed):
            self.assertEqual(keyboard_bt.connect_now(MAC), 'failed')

    def test_keyboard_hid_ready_looks_for_hog_device(self):
        hid = self.root / 'hid'
        hid.mkdir()
        dev = hid / '0005:22D9:3869.000C'
        dev.mkdir()
        driver = self.root / 'driver'
        driver.mkdir()
        with patch.object(keyboard_bt, 'HID_DEVICES', hid):
            # an unbound HID device (attached on the pins) is not "ready"
            self.assertFalse(keyboard_bt.keyboard_hid_ready())
            (dev / 'driver').symlink_to(driver)
            self.assertTrue(keyboard_bt.keyboard_hid_ready())

    def test_link_ready_requires_connected_and_hid_device(self):
        info = f'Device {MAC}\n\tConnected: yes\n'
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'keyboard_hid_ready', return_value=True):
            self.assertTrue(keyboard_bt.link_ready(MAC, timeout=1.0))
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'keyboard_hid_ready', return_value=False):
            self.assertFalse(keyboard_bt.link_ready(MAC, timeout=0.0))

    def test_pair_and_connect_keeps_probing_while_keyboard_sleeps(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tConnected: no\n'
        clock = {'now': 0.0}

        def fake_scan(mac, seconds, abort=None):
            clock['now'] += 1.0
            return False

        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'scan_for_keyboard',
                             side_effect=fake_scan) as scan, \
                patch.object(keyboard_bt, 'connect_now',
                             return_value='failed') as connect_now, \
                patch.object(keyboard_bt, 'link_ready', return_value=False), \
                patch.object(keyboard_bt.time, 'sleep'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']):
            keyboard_bt.pair_and_connect(MAC, window=5.0)
        self.assertEqual(scan.call_count, 5)
        self.assertEqual(connect_now.call_count, 5)

    def test_pair_and_connect_restarts_stuck_bluetooth(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tConnected: no\n'
        clock = {'now': 0.0}

        def fake_scan(mac, seconds, abort=None):
            clock['now'] += 10.0
            return False

        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'scan_for_keyboard', side_effect=fake_scan), \
                patch.object(keyboard_bt, 'connect_now', return_value='in-progress'), \
                patch.object(keyboard_bt, 'restart_bluetooth',
                             return_value=True) as restart, \
                patch.object(keyboard_bt, 'link_ready', return_value=False), \
                patch.object(keyboard_bt.time, 'sleep'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']):
            keyboard_bt.pair_and_connect(MAC, window=200.0)
        self.assertGreaterEqual(restart.call_count, 1)

    def test_pair_and_connect_connects_when_keyboard_wakes(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'scan_for_keyboard', return_value=True), \
                patch.object(keyboard_bt, 'connect_now',
                             return_value='connected') as connect_now, \
                patch.object(keyboard_bt.time, 'sleep'):
            keyboard_bt.pair_and_connect(MAC)
        connect_now.assert_called_once_with(MAC)

    def test_debouncer_ignores_short_flaps(self):
        debouncer = keyboard_bt.AttachDebouncer(stable_seconds=1.0)
        self.assertTrue(debouncer.update(True, 0.0))
        self.assertIsNone(debouncer.update(True, 0.5))
        # brief lift-off: detached for 0.4 s, then back on the pins
        self.assertIsNone(debouncer.update(False, 1.0))
        self.assertIsNone(debouncer.update(False, 1.4))
        self.assertIsNone(debouncer.update(True, 1.9))
        self.assertTrue(debouncer.state)
        # a real detach is reported once after the debounce delay
        self.assertIsNone(debouncer.update(False, 2.0))
        self.assertIsNone(debouncer.update(False, 2.9))
        self.assertFalse(debouncer.update(False, 3.1))
        self.assertIsNone(debouncer.update(False, 3.5))
        self.assertIsNone(debouncer.update(True, 4.0))
        self.assertTrue(debouncer.update(True, 5.0))

    def test_scan_for_keyboard_sees_advertising(self):
        log = self.root / 'scan.log'
        expected = f'[CHG] Device {MAC} RSSI: -44\n'
        fake = Mock()
        fake.wait.return_value = 0
        commands = []

        def fake_popen(cmd, **kwargs):
            commands.append(cmd)
            Path(kwargs['stdout'].name).write_text(expected, encoding='ascii')
            return fake

        with patch.object(keyboard_bt, 'scan_log', return_value=log), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=''), \
                patch.object(keyboard_bt.subprocess, 'Popen', side_effect=fake_popen), \
                patch.object(keyboard_bt.time, 'sleep'):
            self.assertTrue(keyboard_bt.scan_for_keyboard(MAC, 5.0))
        fake.terminate.assert_called_once_with()
        # bluetoothctl must keep scanning when stdin is /dev/null
        self.assertIn('--timeout', commands[0])
        self.assertEqual(commands[0][-2:], ['scan', 'on'])

    def test_detach_worker_auto_pairs_unknown_device(self):
        with patch.object(keyboard_bt, 'load_addr', return_value=MAC), \
                patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=''), \
                patch.object(keyboard_bt, 'auto_pair') as auto_pair:
            keyboard_bt.detach_worker()
        auto_pair.assert_called_once_with(MAC)

    def test_detach_worker_connects_paired_device(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'load_addr', return_value=MAC), \
                patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'pair_and_connect') as pair_and_connect:
            keyboard_bt.detach_worker()
        pair_and_connect.assert_called_once_with(MAC, abort=None)

    def test_auto_pair_scans_pairs_and_connects(self):
        scan = Mock()
        infos = [
            '',  # first poll: not seen yet
            f'Device {MAC}\n\tName: OnePlus Pad Pro Keyboard\n',
        ]
        with patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', side_effect=infos), \
                patch.object(keyboard_bt, 'btctl',
                             return_value=result('Pairing successful')) as btctl, \
                patch.object(keyboard_bt.subprocess, 'Popen', return_value=scan), \
                patch.object(keyboard_bt, 'pair_and_connect') as pair_and_connect, \
                patch.object(keyboard_bt.time, 'sleep'):
            keyboard_bt.auto_pair(MAC)
        scan.terminate.assert_called_once_with()
        btctl.assert_any_call('unblock', MAC, timeout=8)
        btctl.assert_any_call('trust', MAC, timeout=8)
        btctl.assert_any_call('--agent', 'NoInputNoOutput', 'pair', MAC, timeout=25)
        pair_and_connect.assert_called_once_with(MAC)

    def test_auto_pair_gives_up_without_advertising(self):
        scan = Mock()
        with patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=''), \
                patch.object(keyboard_bt, 'btctl') as btctl, \
                patch.object(keyboard_bt.subprocess, 'Popen', return_value=scan), \
                patch.object(keyboard_bt, 'pair_and_connect') as pair_and_connect, \
                patch.object(keyboard_bt.time, 'sleep'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=[0.0, 0.0, 25.0]):
            keyboard_bt.auto_pair(MAC)
        scan.terminate.assert_called_once_with()
        self.assertEqual(btctl.call_args_list, [call('unblock', MAC, timeout=8)])
        pair_and_connect.assert_not_called()

    def test_bt_info_ignores_unknown_device(self):
        with patch.object(keyboard_bt, 'btctl',
                          return_value=result(f'Device {MAC} not available\n')):
            self.assertEqual(keyboard_bt.bt_info(MAC), '')
        info = f'Device {MAC}\n\tConnected: yes\n'
        with patch.object(keyboard_bt, 'btctl', return_value=result(info)):
            self.assertEqual(keyboard_bt.bt_info(MAC), info)


if __name__ == '__main__':
    unittest.main()
