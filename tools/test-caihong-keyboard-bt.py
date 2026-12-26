#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
import importlib.machinery
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


PROJECT = Path(__file__).resolve().parents[1]
WORKSPACE = PROJECT.parent
SOURCE = PROJECT / 'rootfs/archlinuxarm/usr/local/sbin/caihong-keyboard-bt'
MAC = '7C:6C:F0:B7:37:8D'
OTHER_MAC = 'AA:BB:CC:DD:EE:FF'

loader = importlib.machinery.SourceFileLoader('default_keyboard_bt', str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
keyboard_bt = importlib.util.module_from_spec(spec)
loader.exec_module(keyboard_bt)

# Module defaults before the per-test temporary directories are patched in.
DEFAULT_UNBOUND_FILE = keyboard_bt.UNBOUND_FILE
DEFAULT_PERSIST_DIR = keyboard_bt.PERSIST_DIR


def result(stdout, returncode=0):
    return subprocess.CompletedProcess(['bluetoothctl'], returncode, stdout, '')


class KeyboardBluetoothTests(unittest.TestCase):
    def setUp(self):
        output = WORKSPACE / 'build/caihong-keyboard-bt-tests'
        output.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=output)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.run_dir = self.root / 'run'
        self.persist_dir = self.root / 'persist'
        self.unbound_file = self.persist_dir / 'unbound'
        self.provisioned_file = self.persist_dir / 'provisioned'
        self.state_patches = (
            patch.multiple(keyboard_bt, RUN_DIR=self.run_dir,
                           RUN_ADDR=self.run_dir / 'addr',
                           UNBOUND_FILE=self.unbound_file,
                           PROVISIONED_FILE=self.provisioned_file,
                           PERSIST_DIR=self.persist_dir,
                           PERSIST_ADDR=self.persist_dir / 'addr'),
        )
        self.state_patches[0].start()
        self.addCleanup(self.state_patches[0].stop)

    def _fake_hid_tree(self, dev_id='0005:22D9:3869.000C', uniq=MAC, bound=True):
        hid = self.root / 'hid'
        devices = hid / 'devices'
        dev = devices / dev_id
        dev.mkdir(parents=True, exist_ok=True)
        (dev / 'uevent').write_text(
            f'HID_ID=0005:000022D9:00003869\nHID_UNIQ={uniq.lower()}\n',
            encoding='ascii')
        driver = hid / 'drivers' / 'hid-multitouch'
        driver.mkdir(parents=True, exist_ok=True)
        (driver / 'unbind').write_text('')
        probe = hid / 'drivers_probe'
        probe.write_text('')
        if bound:
            (dev / 'driver').symlink_to(driver)
        patches = (
            patch.object(keyboard_bt, 'HID_DEVICES', devices),
            patch.object(keyboard_bt, 'HID_DRIVERS', hid / 'drivers'),
            patch.object(keyboard_bt, 'HID_PROBE', probe),
        )
        return dev, driver, patches

    @staticmethod
    def _enter(patches):
        for item in patches:
            item.start()

    @staticmethod
    def _exit(patches):
        for item in reversed(patches):
            item.stop()

    def test_save_and_load_address(self):
        keyboard_bt.save_addr(MAC)
        self.assertEqual((self.run_dir / 'addr').read_text().strip(), MAC)
        self.assertEqual((self.persist_dir / 'addr').read_text().strip(), MAC)
        (self.run_dir / 'addr').unlink()
        self.assertEqual(keyboard_bt.load_addr(), MAC)
        (self.persist_dir / 'addr').write_text('not-a-mac\n')
        (self.run_dir / 'addr').unlink(missing_ok=True)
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

    def test_unbind_keyboard_hid_keeps_link_uses_pogo_only(self):
        dev, driver, patches = self._fake_hid_tree()
        self._enter(patches)
        try:
            self.assertTrue(keyboard_bt.keyboard_hid_ready(MAC))
            self.assertTrue(keyboard_bt.unbind_keyboard_hid(MAC))
            self.assertEqual((driver / 'unbind').read_text().strip(), dev.name)
            self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})
            (dev / 'driver').unlink()
            self.assertFalse(keyboard_bt.keyboard_hid_ready(MAC))
            self.assertFalse(keyboard_bt.unbind_keyboard_hid(MAC))
        finally:
            self._exit(patches)

    def test_bind_keyboard_hid_restores_only_service_unbound_device(self):
        dev, driver, patches = self._fake_hid_tree(bound=False)
        self._enter(patches)
        try:
            self.assertFalse(keyboard_bt.keyboard_hid_ready(MAC))
            # A device unbound by someone else is never restored.
            self.assertFalse(keyboard_bt.bind_keyboard_hid(MAC))
            self.assertEqual((self.root / 'hid' / 'drivers_probe').read_text(), '')
            # Simulate a previous service run that unbound this device.
            keyboard_bt.save_unbound({(MAC, dev.name)})
            self.assertTrue(keyboard_bt.bind_keyboard_hid(MAC))
            self.assertEqual((self.root / 'hid' / 'drivers_probe').read_text().strip(),
                             dev.name)
            self.assertEqual(keyboard_bt.load_unbound(), set())
            # Once bound again nothing is left to do.
            (dev / 'driver').symlink_to(driver)
            self.assertFalse(keyboard_bt.bind_keyboard_hid(MAC))
            self.assertTrue(keyboard_bt.keyboard_hid_ready(MAC))
        finally:
            self._exit(patches)

    def test_unbound_state_lives_in_persistent_state_dir(self):
        # /run is cleared when the service stops, crashes or restarts.
        self.assertEqual(DEFAULT_UNBOUND_FILE.parent, DEFAULT_PERSIST_DIR)

    def test_unbind_tracks_already_unbound_target_after_restart(self):
        # A restarted service has lost its in-memory state while the HID
        # device stays unbound in the kernel.  Adopt the target device so the
        # next detach restores it, without touching other keyboards.
        dev, driver, patches = self._fake_hid_tree(bound=False)
        other, other_driver, _ = self._fake_hid_tree('0005:22D9:3869.000D',
                                                     OTHER_MAC, bound=False)
        self._enter(patches)
        try:
            self.assertTrue(keyboard_bt.unbind_keyboard_hid(MAC))
            # Recorded under the persistent state dir, not /run.
            self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})
            self.assertTrue(self.unbound_file.exists())
            self.assertEqual(self.unbound_file.parent, self.persist_dir)
            self.assertFalse(keyboard_bt.unbind_keyboard_hid(MAC))
            self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})
            self.assertTrue(keyboard_bt.bind_keyboard_hid(MAC))
            probe = self.root / 'hid' / 'drivers_probe'
            self.assertEqual(probe.read_text().strip().splitlines(), [dev.name])
            self.assertEqual(keyboard_bt.load_unbound(), set())
            # The other unbound keyboard was never adopted or probed.
            self.assertFalse(keyboard_bt.keyboard_hid_ready(OTHER_MAC))
            self.assertNotIn(other.name, probe.read_text())
        finally:
            self._exit(patches)

    def test_bind_drops_stale_hid_records_for_target_only(self):
        dev, driver, patches = self._fake_hid_tree(bound=False)
        stale = '0005:22D9:3869.0009'
        other_stale = (OTHER_MAC, '0005:22D9:3869.0008')
        keyboard_bt.save_unbound({(MAC, stale), (MAC, dev.name), other_stale})
        self._enter(patches)
        try:
            self.assertTrue(keyboard_bt.bind_keyboard_hid(MAC))
            probe = self.root / 'hid' / 'drivers_probe'
            self.assertEqual(probe.read_text().strip(), dev.name)
            self.assertEqual(keyboard_bt.load_unbound(), {other_stale})
        finally:
            self._exit(patches)

    def test_multiple_keyboards_are_isolated_by_hid_uniq(self):
        dev_a, driver_a, patches = self._fake_hid_tree('0005:22D9:3869.000C', MAC)
        dev_b, driver_b, _ = self._fake_hid_tree('0005:22D9:3869.000D', OTHER_MAC)
        self._enter(patches)
        try:
            self.assertEqual(keyboard_bt.keyboard_hid_devices(MAC), [dev_a])
            self.assertEqual(keyboard_bt.keyboard_hid_devices(OTHER_MAC), [dev_b])
            # Attaching A unbinds only A; B's HID stays untouched.
            self.assertTrue(keyboard_bt.unbind_keyboard_hid(MAC))
            self.assertEqual((driver_a / 'unbind').read_text().strip(), dev_a.name)
            self.assertTrue((dev_b / 'driver').exists())
            self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev_a.name)})
            (dev_a / 'driver').unlink()
            # A is connected but its HID is unbound; B being bound must not
            # make link_ready(A) report success.
            info_a = f'Device {MAC}\n\tPaired: yes\n\tConnected: yes\n'
            with patch.object(keyboard_bt, 'bt_info', return_value=info_a):
                self.assertFalse(keyboard_bt.link_ready(MAC, timeout=0.0))
            # Detaching A restores only A and only what we unbound.
            self.assertTrue(keyboard_bt.bind_keyboard_hid(MAC))
            self.assertEqual((self.root / 'hid' / 'drivers_probe').read_text().strip(),
                             dev_a.name)
            self.assertEqual(keyboard_bt.load_unbound(), set())
            self.assertFalse(keyboard_bt.bind_keyboard_hid(OTHER_MAC))
        finally:
            self._exit(patches)

    def test_connect_paired_does_not_unblock_or_pair(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tBlocked: yes\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'btctl') as btctl:
            keyboard_bt.connect_paired(MAC)
        btctl.assert_not_called()

    def test_connect_paired_scans_then_connects(self):
        state = {'connected': False}

        def fake_info(mac):
            connected = 'yes' if state['connected'] else 'no'
            return (f'Device {mac}\n\tPaired: yes\n\tBlocked: no\n'
                    f'\tConnected: {connected}\n')

        def fake_btctl(*args, timeout=10):
            if args[0] == 'connect':
                state['connected'] = True
            return result('')

        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', side_effect=fake_info), \
                patch.object(keyboard_bt, 'link_ready', return_value=True), \
                patch.object(keyboard_bt, 'scan_for_keyboard', return_value=True) as scan, \
                patch.object(keyboard_bt, 'btctl', side_effect=fake_btctl) as btctl, \
                patch.object(keyboard_bt.time, 'sleep'):
            keyboard_bt.connect_paired(MAC)
        btctl.assert_called_once_with('connect', MAC, timeout=15)
        scan.assert_called_once()

    def test_connect_paired_binds_unbound_hid_when_link_is_already_up(self):
        dev, driver, patches = self._fake_hid_tree(bound=False)
        self._enter(patches)
        try:
            keyboard_bt.save_unbound({(MAC, dev.name)})
            info = f'Device {MAC}\n\tPaired: yes\n\tBlocked: no\n\tConnected: yes\n'

            def fake_bind(mac):
                (dev / 'driver').symlink_to(driver)
                return True

            with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                    patch.object(keyboard_bt, 'bt_info', return_value=info), \
                    patch.object(keyboard_bt, 'bind_keyboard_hid',
                                 side_effect=fake_bind) as bind, \
                    patch.object(keyboard_bt, 'btctl') as btctl:
                keyboard_bt.connect_paired(MAC, window=5.0)
                bind.assert_called_with(MAC)
                btctl.assert_not_called()
                self.assertTrue(keyboard_bt.link_ready(MAC, timeout=0.0))
        finally:
            self._exit(patches)

    def test_connect_now_reports_pending_when_bluetoothctl_gives_no_reply(self):
        with patch.object(keyboard_bt, 'link_ready', return_value=False), \
                patch.object(keyboard_bt, 'btctl', return_value=None) as btctl:
            self.assertEqual(keyboard_bt.connect_now(MAC), 'in-progress')
        btctl.assert_called_once_with('connect', MAC, timeout=15)

    def test_connect_paired_skips_when_reattached(self):
        with patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'btctl') as btctl:
            keyboard_bt.connect_paired(MAC)
        btctl.assert_not_called()

    def test_connect_paired_ignores_link_without_hid_device(self):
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
            keyboard_bt.connect_paired(MAC, window=20.0)
        btctl.assert_not_called()

    def test_connect_now_reports_pending_attempt_without_unblocking(self):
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

    def test_keyboard_hid_ready_looks_for_target_hog_device(self):
        hid = self.root / 'hid'
        dev = hid / '0005:22D9:3869.000C'
        dev.mkdir(parents=True)
        (dev / 'uevent').write_text(f'HID_UNIQ={MAC.lower()}\n', encoding='ascii')
        driver = self.root / 'driver'
        driver.mkdir()
        with patch.object(keyboard_bt, 'HID_DEVICES', hid):
            # an unbound HID device (attached on the pins) is not "ready"
            self.assertFalse(keyboard_bt.keyboard_hid_ready(MAC))
            (dev / 'driver').symlink_to(driver)
            self.assertTrue(keyboard_bt.keyboard_hid_ready(MAC))
            self.assertFalse(keyboard_bt.keyboard_hid_ready(OTHER_MAC))

    def test_link_ready_requires_connected_and_target_hid_device(self):
        info = f'Device {MAC}\n\tConnected: yes\n'
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'keyboard_hid_ready', return_value=True) as ready:
            self.assertTrue(keyboard_bt.link_ready(MAC, timeout=1.0))
            ready.assert_called_with(MAC)
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'keyboard_hid_ready', return_value=False):
            self.assertFalse(keyboard_bt.link_ready(MAC, timeout=0.0))

    def test_connect_paired_keeps_probing_while_keyboard_sleeps(self):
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
            keyboard_bt.connect_paired(MAC, window=5.0)
        self.assertEqual(scan.call_count, 5)
        self.assertEqual(connect_now.call_count, 5)

    def test_connect_paired_limits_in_progress_retries_without_restarting_bluetooth(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tConnected: no\n'
        clock = {'now': 0.0}

        def fake_scan(mac, seconds, abort=None):
            clock['now'] += 10.0
            return False

        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'scan_for_keyboard', side_effect=fake_scan), \
                patch.object(keyboard_bt, 'connect_now',
                             return_value='in-progress') as connect_now, \
                patch.object(keyboard_bt, 'link_ready', return_value=False), \
                patch.object(keyboard_bt.subprocess, 'run') as run, \
                patch.object(keyboard_bt.time, 'sleep'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']):
            keyboard_bt.connect_paired(MAC, window=200.0)
        self.assertEqual(connect_now.call_count, keyboard_bt.MAX_IN_PROGRESS_ATTEMPTS)
        run.assert_not_called()

    def test_connect_paired_connects_when_keyboard_wakes(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'scan_for_keyboard', return_value=True), \
                patch.object(keyboard_bt, 'connect_now',
                             return_value='connected') as connect_now, \
                patch.object(keyboard_bt.time, 'sleep'):
            keyboard_bt.connect_paired(MAC)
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

    def test_main_unbinds_on_attach_guard_and_restores_on_detach(self):
        dev, driver, hid_patches = self._fake_hid_tree(bound=True)
        serial = self.root / 'serial' / 'serial1-0'
        serial.mkdir(parents=True)
        (serial / 'attached').write_text('1\n', encoding='ascii')
        (serial / 'bdaddr').write_text(MAC.lower() + '\n', encoding='ascii')
        probe = self.root / 'hid' / 'drivers_probe'
        clock = {'now': 0.0}
        seen = {}

        def fake_sleep(seconds):
            clock['now'] += 0.5
            t = round(clock['now'], 1)
            if t == 2.0:
                # BlueZ re-probed the keyboard's HID device while attached;
                # the fake unbind file does not remove the driver symlink.
                (driver / 'unbind').write_text('', encoding='ascii')
            elif t == 5.5:
                seen['guard_unbound'] = (
                    (driver / 'unbind').read_text().strip() == dev.name)
                (dev / 'driver').unlink()
            elif t == 6.0:
                (serial / 'attached').write_text('0\n', encoding='ascii')
            elif t == 7.5:
                seen['restored_on_detach'] = (
                    probe.read_text().strip() == dev.name)
                seen['unbound_empty'] = keyboard_bt.load_unbound() == set()
            elif t == 8.0:
                raise KeyboardInterrupt

        # The keyboard was already paired before this service first saw it;
        # the attach path must not start a pairing worker for it.
        keyboard_bt.mark_provisioned(MAC)
        start_worker = Mock()
        stop_worker = Mock()
        self._enter(hid_patches)
        try:
            with patch.multiple(keyboard_bt,
                                SERIAL_DEVICES=self.root / 'serial',
                                start_worker=start_worker,
                                stop_worker=stop_worker), \
                    patch.object(keyboard_bt.time, 'monotonic',
                                 side_effect=lambda: clock['now']), \
                    patch.object(keyboard_bt.time, 'sleep', side_effect=fake_sleep):
                with self.assertRaises(KeyboardInterrupt):
                    keyboard_bt.main()
            self.assertTrue(seen.get('guard_unbound'))
            self.assertTrue(seen.get('restored_on_detach'))
            self.assertTrue(seen.get('unbound_empty'))
            self.assertEqual(
                (self.persist_dir / 'addr').read_text().strip(), MAC)
            start_worker.assert_called_once_with()
            self.assertTrue(stop_worker.called)
        finally:
            self._exit(hid_patches)

    def test_main_starts_attach_worker_for_unprovisioned_keyboard(self):
        dev, driver, hid_patches = self._fake_hid_tree()
        serial = self.root / 'serial' / 'serial1-0'
        serial.mkdir(parents=True)
        (serial / 'attached').write_text('1\n', encoding='ascii')
        (serial / 'bdaddr').write_text(MAC.lower() + '\n', encoding='ascii')
        clock = {'now': 0.0}

        def fake_sleep(seconds):
            clock['now'] += 0.5
            raise KeyboardInterrupt

        start_worker = Mock()
        stop_worker = Mock()
        self._enter(hid_patches)
        try:
            with patch.multiple(keyboard_bt,
                                SERIAL_DEVICES=self.root / 'serial',
                                start_worker=start_worker,
                                stop_worker=stop_worker), \
                    patch.object(keyboard_bt.time, 'monotonic',
                                 side_effect=lambda: clock['now']), \
                    patch.object(keyboard_bt.time, 'sleep', side_effect=fake_sleep):
                with self.assertRaises(KeyboardInterrupt):
                    keyboard_bt.main()
        finally:
            self._exit(hid_patches)
        start_worker.assert_called_once_with(attach_mac=MAC)
        self.assertEqual(keyboard_bt.load_provisioned(), set())
        self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})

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

    def test_hid_match_uses_uniq_when_pnp_ids_are_zero(self):
        # After re-pairing, BlueZ created the HOG uHID device with vendor and
        # product 0000:0000 because the PnP ID read failed; HID_UNIQ is still
        # the keyboard address and must drive unbind/rebind.
        dev, driver, patches = self._fake_hid_tree('0005:0000:0000.0003', MAC)
        self._enter(patches)
        try:
            self.assertTrue(keyboard_bt.keyboard_hid_ready(MAC))
            self.assertTrue(keyboard_bt.unbind_keyboard_hid(MAC))
            self.assertEqual((driver / 'unbind').read_text().strip(), dev.name)
            self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})
            self.assertEqual(keyboard_bt.keyboard_hid_devices(OTHER_MAC), [])
        finally:
            self._exit(patches)

    def test_auto_pair_scans_pairs_trusts_and_records(self):
        unpaired = f'Device {MAC}\n\tPaired: no\n\tBlocked: no\n'
        paired = f'Device {MAC}\n\tPaired: yes\n\tBlocked: no\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'bt_info',
                             side_effect=['', unpaired, paired]), \
                patch.object(keyboard_bt, 'scan_for_keyboard',
                             return_value=True) as scan, \
                patch.object(keyboard_bt, 'pair_keyboard',
                             return_value=(True, 'Pairing successful\n')) as pair, \
                patch.object(keyboard_bt, 'btctl',
                             return_value=result('')) as btctl:
            self.assertTrue(keyboard_bt.auto_pair(MAC, require_attached=True))
        scan.assert_called_once_with(MAC, keyboard_bt.SCAN_SLICE_SECONDS, None,
                                     require_attached=True)
        pair.assert_called_once_with(MAC)
        btctl.assert_called_once_with('trust', MAC, timeout=8)
        self.assertEqual(keyboard_bt.load_provisioned(), {MAC})
        self.assertEqual(self.provisioned_file.read_text().splitlines(), [MAC])

    def test_auto_pair_honours_existing_pairing_without_trusting(self):
        paired = f'Device {MAC}\n\tPaired: yes\n\tBlocked: no\n'
        with patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=paired), \
                patch.object(keyboard_bt, 'scan_for_keyboard') as scan, \
                patch.object(keyboard_bt, 'btctl') as btctl:
            self.assertTrue(keyboard_bt.auto_pair(MAC, require_attached=True))
        scan.assert_not_called()
        btctl.assert_not_called()
        self.assertEqual(keyboard_bt.load_provisioned(), {MAC})

    def test_auto_pair_failure_leaves_keyboard_unprovisioned(self):
        unpaired = f'Device {MAC}\n\tPaired: no\n\tBlocked: no\n'
        failed = (False, 'Failed to pair: org.bluez.Error.AuthenticationFailed')
        with patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'bt_info',
                             side_effect=['', unpaired, unpaired]), \
                patch.object(keyboard_bt, 'scan_for_keyboard', return_value=True), \
                patch.object(keyboard_bt, 'pair_keyboard',
                             return_value=failed) as pair, \
                patch.object(keyboard_bt, 'btctl') as btctl:
            self.assertFalse(keyboard_bt.auto_pair(MAC, require_attached=True))
        pair.assert_called_once_with(MAC)
        btctl.assert_not_called()
        self.assertFalse(self.provisioned_file.exists())
        self.assertEqual(keyboard_bt.load_provisioned(), set())

    def _fake_pair_proc(self, output='Pairing successful\n'):
        proc = Mock()
        proc.poll.return_value = None
        proc.communicate.return_value = (output, None)

        def terminate():
            proc.poll.return_value = 0

        proc.terminate.side_effect = terminate
        return proc

    def test_pair_keyboard_stops_once_bonded_and_hid_ready(self):
        # bluetoothctl --timeout N pair only exits when its timer fires, even
        # after "Pairing successful".  Paired alone is not enough to stop it:
        # BlueZ sets Paired before HOG is connected, and stopping there left
        # the keyboard paired without any HID input device on real hardware.
        proc = self._fake_pair_proc()
        with patch.object(keyboard_bt.subprocess, 'Popen',
                          return_value=proc) as popen, \
                patch.object(keyboard_bt, 'bt_info',
                             side_effect=['Paired: no', 'Paired: yes',
                                          'Paired: yes']) as info, \
                patch.object(keyboard_bt, 'keyboard_hid_ready',
                             side_effect=[False, True]) as hid_ready, \
                patch.object(keyboard_bt.time, 'sleep') as sleep:
            paired, output = keyboard_bt.pair_keyboard(MAC)
        self.assertTrue(paired)
        self.assertIn('Pairing successful', output)
        self.assertEqual(popen.call_args.args[0], [
            'bluetoothctl', '--timeout', str(keyboard_bt.PAIR_TIMEOUT_SECONDS),
            '--agent', 'NoInputNoOutput', 'pair', MAC])
        # Kept waiting while only Paired was set, then stopped once the
        # keyboard's uHID device was bound.
        self.assertEqual(info.call_count, 3)
        self.assertEqual(hid_ready.call_count, 2)
        self.assertEqual(sleep.call_count, 2)
        proc.terminate.assert_called_once_with()
        proc.kill.assert_not_called()

    def test_pair_keyboard_accepts_paired_without_hid_after_timeout(self):
        # If the HID device never shows up, the bond itself still counts
        # (same outcome as before), but bluetoothctl is stopped at the end.
        proc = self._fake_pair_proc()
        with patch.object(keyboard_bt.subprocess, 'Popen', return_value=proc), \
                patch.object(keyboard_bt, 'bt_info',
                             return_value='Paired: yes') as info, \
                patch.object(keyboard_bt, 'keyboard_hid_ready',
                             return_value=False), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=[0.0, 1.0, 100.0]), \
                patch.object(keyboard_bt.time, 'sleep') as sleep:
            paired, _ = keyboard_bt.pair_keyboard(MAC)
        self.assertTrue(paired)
        self.assertEqual(info.call_count, 2)
        sleep.assert_called_once_with(0.5)
        proc.terminate.assert_called_once_with()
        proc.kill.assert_not_called()

    def test_pair_keyboard_timeout_reports_failure(self):
        proc = self._fake_pair_proc('Attempting to pair with 7C:6C:F0:B7:37:8D\n')
        unpaired = f'Device {MAC}\n\tPaired: no\n'
        with patch.object(keyboard_bt.subprocess, 'Popen', return_value=proc), \
                patch.object(keyboard_bt, 'bt_info', return_value=unpaired), \
                patch.object(keyboard_bt, 'keyboard_hid_ready',
                             return_value=False), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=[0.0, 1.0, 100.0]), \
                patch.object(keyboard_bt.time, 'sleep') as sleep:
            paired, detail = keyboard_bt.pair_keyboard(MAC)
        self.assertFalse(paired)
        self.assertIn('Attempting to pair', detail)
        sleep.assert_called_once_with(0.5)
        proc.terminate.assert_called_once_with()
        proc.kill.assert_not_called()

    def test_auto_pair_never_touches_blocked_keyboard(self):
        blocked = f'Device {MAC}\n\tPaired: no\n\tBlocked: yes\n'
        with patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=blocked), \
                patch.object(keyboard_bt, 'scan_for_keyboard') as scan, \
                patch.object(keyboard_bt, 'btctl') as btctl:
            self.assertFalse(keyboard_bt.auto_pair(MAC, require_attached=True))
        scan.assert_not_called()
        btctl.assert_not_called()
        self.assertEqual(keyboard_bt.load_provisioned(), set())

    def test_attach_worker_records_existing_pairing_without_trust(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tBlocked: no\n'
        with patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'auto_pair') as auto_pair, \
                patch.object(keyboard_bt, 'btctl') as btctl:
            keyboard_bt.attach_worker(MAC)
        auto_pair.assert_not_called()
        btctl.assert_not_called()
        self.assertEqual(keyboard_bt.load_provisioned(), {MAC})

    def test_attach_worker_pairs_new_keyboard_while_attached(self):
        with patch.object(keyboard_bt, 'bt_info', return_value=''), \
                patch.object(keyboard_bt, 'auto_pair', return_value=True) as auto_pair, \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'unbind_keyboard_hid') as unbind:
            keyboard_bt.attach_worker(MAC)
        auto_pair.assert_called_once_with(MAC, require_attached=True, abort=None)
        unbind.assert_called_once_with(MAC)

    def test_attach_worker_does_not_unbind_after_detach_or_stop(self):
        # Pairing finishes after the keyboard was already taken off (or the
        # attach worker was stopped for the detach): the HID device must stay
        # bound so Bluetooth input works without the pins.
        abort = Mock()
        abort.is_set.side_effect = [False, True]
        with patch.object(keyboard_bt, 'bt_info', return_value=''), \
                patch.object(keyboard_bt, 'auto_pair', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=True), \
                patch.object(keyboard_bt, 'unbind_keyboard_hid') as unbind:
            keyboard_bt.attach_worker(MAC, abort)
        unbind.assert_not_called()
        with patch.object(keyboard_bt, 'bt_info', return_value=''), \
                patch.object(keyboard_bt, 'auto_pair', return_value=True), \
                patch.object(keyboard_bt, 'keyboard_attached', return_value=False), \
                patch.object(keyboard_bt, 'unbind_keyboard_hid') as unbind:
            keyboard_bt.attach_worker(MAC)
        unbind.assert_not_called()

    def test_attach_worker_skips_provisioned_or_blocked_devices(self):
        keyboard_bt.mark_provisioned(MAC)
        with patch.object(keyboard_bt, 'bt_info') as info, \
                patch.object(keyboard_bt, 'auto_pair') as auto_pair:
            keyboard_bt.attach_worker(MAC)
        info.assert_not_called()
        auto_pair.assert_not_called()
        # A different new keyboard that is blocked is left alone.
        blocked = f'Device {OTHER_MAC}\n\tPaired: no\n\tBlocked: yes\n'
        with patch.object(keyboard_bt, 'bt_info', return_value=blocked), \
                patch.object(keyboard_bt, 'auto_pair') as auto_pair:
            keyboard_bt.attach_worker(OTHER_MAC)
        auto_pair.assert_not_called()
        self.assertNotIn(OTHER_MAC, keyboard_bt.load_provisioned())

    def test_detach_worker_auto_pairs_unprovisioned_keyboard(self):
        paired = f'Device {MAC}\n\tPaired: yes\n\tBlocked: no\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'load_addr', return_value=MAC), \
                patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', side_effect=['', paired]), \
                patch.object(keyboard_bt, 'auto_pair', return_value=True) as auto_pair, \
                patch.object(keyboard_bt, 'connect_paired') as connect_paired:
            keyboard_bt.detach_worker()
        auto_pair.assert_called_once_with(MAC, require_attached=False, abort=None)
        connect_paired.assert_called_once_with(MAC, abort=None)

    def test_detach_worker_never_repairs_keyboard_removed_by_user(self):
        keyboard_bt.mark_provisioned(MAC)
        with patch.object(keyboard_bt, 'load_addr', return_value=MAC), \
                patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=''), \
                patch.object(keyboard_bt, 'auto_pair') as auto_pair, \
                patch.object(keyboard_bt, 'btctl') as btctl:
            keyboard_bt.detach_worker()
        auto_pair.assert_not_called()
        btctl.assert_not_called()

    def test_detach_worker_respects_blocked_device(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tBlocked: yes\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'load_addr', return_value=MAC), \
                patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'btctl') as btctl:
            keyboard_bt.detach_worker()
        btctl.assert_not_called()

    def test_detach_worker_connects_paired_device(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tBlocked: no\n\tConnected: no\n'
        with patch.object(keyboard_bt, 'load_addr', return_value=MAC), \
                patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'connect_paired') as connect_paired:
            keyboard_bt.detach_worker()
        connect_paired.assert_called_once_with(MAC, abort=None)

    def test_detach_worker_restores_hid_for_already_connected_target(self):
        info = f'Device {MAC}\n\tPaired: yes\n\tBlocked: no\n\tConnected: yes\n'
        with patch.object(keyboard_bt, 'load_addr', return_value=MAC), \
                patch.object(keyboard_bt, 'wait_powered', return_value=True), \
                patch.object(keyboard_bt, 'bt_info', return_value=info), \
                patch.object(keyboard_bt, 'connect_paired') as connect_paired, \
                patch.object(keyboard_bt, 'bind_keyboard_hid') as bind:
            keyboard_bt.detach_worker()
        connect_paired.assert_not_called()
        bind.assert_called_once_with(MAC)

    def test_bt_info_ignores_unknown_device(self):
        with patch.object(keyboard_bt, 'btctl',
                          return_value=result(f'Device {MAC} not available\n')):
            self.assertEqual(keyboard_bt.bt_info(MAC), '')
        info = f'Device {MAC}\n\tConnected: yes\n'
        with patch.object(keyboard_bt, 'btctl', return_value=result(info)):
            self.assertEqual(keyboard_bt.bt_info(MAC), info)


if __name__ == '__main__':
    unittest.main()
