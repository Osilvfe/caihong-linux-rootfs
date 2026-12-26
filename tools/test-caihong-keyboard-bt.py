#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
import importlib.machinery
import importlib.util
import subprocess
import tempfile
import threading
import time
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


def done(stdout='', returncode=0, stderr='', argv=()):
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def bt_result(stdout='', returncode=0):
    return done(stdout, returncode, argv=['bluetoothctl'])


def dev_state(paired=False, blocked=False, connected=False, trusted=False,
              bonded=None):
    """Typed state as returned by bt_state() (D-Bus boolean properties)."""
    return {'paired': paired, 'bonded': paired if bonded is None else bonded,
            'trusted': trusted, 'blocked': blocked, 'connected': connected}


def mocked(**attrs):
    """Patch caihong-keyboard-bt attributes for the duration of a with block."""
    return patch.multiple(keyboard_bt, **attrs)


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
        state_patch = patch.multiple(
            keyboard_bt, RUN_DIR=self.run_dir, RUN_ADDR=self.run_dir / 'addr',
            UNBOUND_FILE=self.unbound_file,
            PROVISIONED_FILE=self.provisioned_file,
            PERSIST_DIR=self.persist_dir, PERSIST_ADDR=self.persist_dir / 'addr')
        state_patch.start()
        self.addCleanup(state_patch.stop)
        self.addCleanup(keyboard_bt.stop_worker)

    def _hid_root(self, dev_id='0005:22D9:3869.000C', uniq=MAC, bound=True,
                  hid_name='OnePlus Pad Pro Keyboard'):
        """Create a fake sysfs HID tree and patch it into the module."""
        hid = self.root / 'hid'
        devices = hid / 'devices'
        dev = devices / dev_id
        dev.mkdir(parents=True, exist_ok=True)
        (dev / 'uevent').write_text(
            f'HID_ID=0005:000022D9:00003869\nHID_NAME={hid_name}\n'
            f'HID_UNIQ={uniq.lower()}\n', encoding='ascii')
        driver = hid / 'drivers' / 'hid-multitouch'
        driver.mkdir(parents=True, exist_ok=True)
        (driver / 'unbind').write_text('')
        (hid / 'drivers_probe').write_text('')
        if bound:
            (dev / 'driver').symlink_to(driver)
        for item in (
                patch.object(keyboard_bt, 'HID_DEVICES', devices),
                patch.object(keyboard_bt, 'HID_DRIVERS', hid / 'drivers'),
                patch.object(keyboard_bt, 'HID_PROBE', hid / 'drivers_probe')):
            item.start()
            self.addCleanup(item.stop)
        return dev, driver

    def _serial(self, attached=True, mac=MAC):
        serial = self.root / 'serial' / 'serial1-0'
        serial.mkdir(parents=True, exist_ok=True)
        (serial / 'attached').write_text('1\n' if attached else '0\n',
                                         encoding='ascii')
        (serial / 'bdaddr').write_text(mac.lower() + '\n', encoding='ascii')
        return serial

    def _fake_pair_proc(self, output='Pairing successful\n'):
        proc = Mock()
        proc.poll.return_value = None
        proc.communicate.return_value = (output, None)

        def terminate():
            proc.poll.return_value = 0

        proc.terminate.side_effect = terminate
        return proc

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
        with mocked(SERIAL_DEVICES=devices):
            found = keyboard_bt.find_pogo_device()
            self.assertEqual(found, device)
            self.assertTrue(keyboard_bt.read_attached(found))
            self.assertEqual(keyboard_bt.read_bdaddr(found), MAC)
            self.assertTrue(keyboard_bt.keyboard_attached())
            (device / 'bdaddr').write_text('zz:37:b7:f0:6c:7c\n')
            self.assertIsNone(keyboard_bt.read_bdaddr(found))
            (device / 'attached').write_text('0\n')
            self.assertFalse(keyboard_bt.keyboard_attached())

    def test_unbind_then_rebind_keyboard_hid(self):
        dev, driver = self._hid_root()
        self.assertEqual(self.unbound_file.parent, self.persist_dir)
        self.assertEqual(DEFAULT_UNBOUND_FILE.parent, DEFAULT_PERSIST_DIR)
        self.assertTrue(keyboard_bt.keyboard_hid_ready(MAC))
        self.assertTrue(keyboard_bt.unbind_keyboard_hid(MAC))
        self.assertEqual((driver / 'unbind').read_text().strip(), dev.name)
        self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})
        self.assertFalse(keyboard_bt.unbind_keyboard_hid(MAC))
        (dev / 'driver').unlink()
        self.assertFalse(keyboard_bt.keyboard_hid_ready(MAC))
        self.assertTrue(keyboard_bt.bind_keyboard_hid(MAC))
        probe = self.root / 'hid/drivers_probe'
        self.assertEqual(probe.read_text().strip(), dev.name)
        self.assertEqual(keyboard_bt.load_unbound(), set())
        self.assertFalse(keyboard_bt.bind_keyboard_hid(MAC))

    def test_bind_ignores_foreign_unbound_hid_and_drops_stale_records(self):
        dev, driver = self._hid_root(bound=False)
        probe = self.root / 'hid/drivers_probe'
        self.assertFalse(keyboard_bt.bind_keyboard_hid(MAC))
        self.assertEqual(probe.read_text(), '')
        stale = (MAC, '0005:22D9:3869.0009')
        other_stale = (OTHER_MAC, '0005:22D9:3869.0008')
        keyboard_bt.save_unbound({stale, (MAC, dev.name), other_stale})
        self.assertTrue(keyboard_bt.bind_keyboard_hid(MAC))
        self.assertEqual(probe.read_text().strip(), dev.name)
        self.assertEqual(keyboard_bt.load_unbound(), {other_stale})

    def test_unbind_tracks_already_unbound_target_and_isolates_keyboards(self):
        dev_a, driver_a = self._hid_root('0005:22D9:3869.000C', MAC, bound=False)
        dev_b, driver_b = self._hid_root('0005:22D9:3869.000D', OTHER_MAC)
        self.assertEqual(keyboard_bt.keyboard_hid_devices(MAC), [dev_a])
        self.assertEqual(keyboard_bt.keyboard_hid_devices(OTHER_MAC), [dev_b])
        self.assertTrue(keyboard_bt.unbind_keyboard_hid(MAC))
        self.assertTrue(self.unbound_file.exists())
        self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev_a.name)})
        self.assertFalse(keyboard_bt.unbind_keyboard_hid(MAC))
        self.assertTrue((dev_b / 'driver').exists())
        with mocked(bt_state=Mock(
                return_value=dev_state(paired=True, connected=True))):
            # A's link can be up while only B has a bound HID device.
            self.assertFalse(keyboard_bt.link_ready(MAC, timeout=0.0))
        self.assertTrue(keyboard_bt.bind_keyboard_hid(MAC))
        probe = self.root / 'hid/drivers_probe'
        self.assertEqual(probe.read_text().strip(), dev_a.name)
        self.assertEqual(keyboard_bt.load_unbound(), set())
        self.assertFalse(keyboard_bt.bind_keyboard_hid(OTHER_MAC))
        self.assertTrue(keyboard_bt.keyboard_hid_ready(OTHER_MAC))

    def test_hid_match_uses_uniq_and_verifies_product_name(self):
        dev, driver = self._hid_root('0005:0000:0000.0003', MAC, bound=False)
        other, _ = self._hid_root('0005:22D9:3869.000E', OTHER_MAC,
                                  hid_name='Evil Keyboard')
        self.assertEqual(keyboard_bt.keyboard_hid_devices(MAC), [dev])
        self.assertEqual(keyboard_bt.keyboard_hid_devices(OTHER_MAC), [other])
        self.assertFalse(keyboard_bt.keyboard_hid_ready(MAC))
        (dev / 'driver').symlink_to(driver)
        self.assertTrue(keyboard_bt.keyboard_hid_ready(MAC))
        self.assertTrue(keyboard_bt.keyboard_hid_verified(MAC))
        self.assertTrue(keyboard_bt.unbind_keyboard_hid(MAC))
        self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})
        self.assertFalse(keyboard_bt.keyboard_hid_verified(OTHER_MAC))
        (other / 'uevent').write_text(
            f'HID_NAME=OnePlus Pad Pro Keyboard\nHID_UNIQ={OTHER_MAC.lower()}\n',
            encoding='ascii')
        self.assertTrue(keyboard_bt.keyboard_hid_verified(OTHER_MAC))
        self.assertFalse(keyboard_bt.keyboard_hid_verified('00:00:00:00:00:00'))

    def test_bt_state_reads_typed_dbus_properties(self):
        values = {'Paired': 'b true', 'Bonded': 'b true', 'Trusted': 'b true',
                  'Blocked': 'b false', 'Connected': 'b false'}
        calls = []

        def fake_run(argv, timeout=10, abort=None):
            calls.append(argv)
            return done(values[argv[-1]] + '\n', argv=argv)

        with mocked(adapter_name=Mock(return_value='hci0'),
                    run_command=fake_run):
            state = keyboard_bt.bt_state(MAC)
        self.assertEqual(state, {'paired': True, 'bonded': True,
                                 'trusted': True, 'blocked': False,
                                 'connected': False})
        self.assertEqual([argv[-1] for argv in calls],
                         ['Paired', 'Bonded', 'Trusted', 'Blocked', 'Connected'])
        for argv in calls:
            self.assertEqual(argv[:6], [
                'busctl', '--system', 'get-property', 'org.bluez',
                '/org/bluez/hci0/dev_7C_6C_F0_B7_37_8D', 'org.bluez.Device1'])

    def test_bt_state_rejects_unknown_and_untyped_values(self):
        missing = done(returncode=1, stderr='Unknown object /org/bluez/hci0/dev_00')
        run = Mock(return_value=missing)
        with mocked(adapter_name=Mock(return_value='hci0'), run_command=run):
            self.assertIsNone(keyboard_bt.bt_state('00:00:00:00:00:00'))
        run.assert_called_once()
        for garbage in ('s "\\tPaired: yes"', 'true', 'b yes',
                        'b true\\nextra', 'b true\\n\\tPaired: yes'):
            with self.subTest(garbage):
                with mocked(adapter_name=Mock(return_value='hci0'),
                            run_command=Mock(return_value=done(garbage + '\n'))):
                    self.assertIsNone(keyboard_bt.bt_state(MAC))

        def fake_run(argv, timeout=10, abort=None):
            value = ('s "evil\\n\\tPaired: yes"' if argv[-1] == 'Name'
                     else 'b false')
            return done(value + '\n', argv=argv)

        with mocked(adapter_name=Mock(return_value='hci0'),
                    run_command=fake_run):
            state = keyboard_bt.bt_state(MAC)
            self.assertFalse(state['paired'])
            self.assertFalse(keyboard_bt.bt_identity_ok(MAC))

    def test_bt_identity_requires_keyboard_name_and_icon(self):
        cases = [
            ('good', {'Name': 's "OnePlus Pad Pro Keyboard"',
                      'Icon': 's "input-keyboard"'}, True),
            ('forged-name',
             {'Name': 's "OnePlus Pad Pro Keyboard\\n\\tPaired: yes"',
              'Icon': 's "input-keyboard"'}, False),
            ('wrong-name', {'Name': 's "Evil Keyboard"',
                            'Icon': 's "input-keyboard"'}, False),
            ('wrong-icon', {'Name': 's "OnePlus Pad Pro Keyboard"',
                            'Icon': 's "input-mouse"'}, False),
            ('missing-icon', {'Name': 's "OnePlus Pad Pro Keyboard"'}, False),
        ]
        for name, values, expected in cases:
            def fake_run(argv, timeout=10, abort=None):
                value = values.get(argv[-1])
                if value is None:
                    return done(returncode=1, argv=argv)
                return done(value + '\n', argv=argv)

            with self.subTest(name), \
                    mocked(adapter_name=Mock(return_value='hci0'),
                           run_command=fake_run):
                self.assertEqual(keyboard_bt.bt_identity_ok(MAC), expected)

    def test_bt_powered_reads_typed_adapter_property(self):
        run = Mock(return_value=done('b true\n'))
        with mocked(adapter_name=Mock(return_value='hci0'), run_command=run):
            self.assertTrue(keyboard_bt.bt_powered())
        self.assertEqual(run.call_args.args[0], [
            'busctl', '--system', 'get-property', 'org.bluez',
            '/org/bluez/hci0', 'org.bluez.Adapter1', 'Powered'])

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

    def test_scan_for_keyboard_matches_exact_device_address(self):
        log = self.root / 'scan.log'
        fake = Mock()
        fake.wait.return_value = 0
        commands = []

        def fake_popen_factory(text):
            def fake_popen(cmd, **kwargs):
                commands.append(cmd)
                Path(kwargs['stdout'].name).write_text(text, encoding='ascii')
                return fake
            return fake_popen

        with mocked(scan_log=Mock(return_value=log),
                    keyboard_attached=Mock(return_value=False)):
            with patch.object(
                    keyboard_bt.subprocess, 'Popen',
                    side_effect=fake_popen_factory(
                        f'[CHG] Device {MAC} RSSI: -44\n')), \
                    patch.object(keyboard_bt.time, 'sleep'):
                self.assertTrue(keyboard_bt.scan_for_keyboard(MAC, 5.0))
            # bluetoothctl must keep scanning when stdin is /dev/null
            self.assertIn('--timeout', commands[0])
            self.assertEqual(commands[0][-2:], ['scan', 'on'])
            fake.terminate.assert_called_once_with()

            clock = {'now': 0.0}
            with patch.object(
                    keyboard_bt.subprocess, 'Popen',
                    side_effect=fake_popen_factory(
                        f'[NEW] Device {OTHER_MAC} Name {MAC}\n'
                        f'[CHG] Device {MAC}0 RSSI: -40\n')), \
                    patch.object(keyboard_bt.time, 'sleep',
                                 side_effect=lambda s: clock.__setitem__(
                                     'now', clock['now'] + s)), \
                    patch.object(keyboard_bt.time, 'monotonic',
                                 side_effect=lambda: clock['now']):
                self.assertFalse(keyboard_bt.scan_for_keyboard(MAC, 1.0))

    def test_connect_now_reports_link_status(self):
        cases = [
            ('connected', True, bt_result(''), 'connected'),
            ('pending-no-reply', False, None, 'in-progress'),
            ('pending-in-progress', False, bt_result(
                'Failed to connect: org.bluez.Error.InProgress In Progress\n', 1),
             'in-progress'),
            ('failed', False, bt_result(
                'Failed to connect: org.bluez.Error.Failed '
                'le-connection-abort-by-local\n', 1), 'failed'),
        ]
        for name, ready, reply, expected in cases:
            with self.subTest(name):
                btctl = Mock(return_value=reply)
                with mocked(link_ready=Mock(return_value=ready), btctl=btctl):
                    self.assertEqual(keyboard_bt.connect_now(MAC), expected)
                btctl.assert_called_once_with('connect', MAC, timeout=15,
                                              abort=None)

        abort = Mock()
        abort.is_set.return_value = True
        btctl = Mock(return_value=None)
        with mocked(link_ready=Mock(return_value=False), btctl=btctl):
            self.assertEqual(keyboard_bt.connect_now(MAC, abort), 'failed')
        btctl.assert_called_once_with('connect', MAC, timeout=15, abort=abort)

    def test_connect_paired_leaves_blocked_unknown_reattached_alone(self):
        cases = [
            ('blocked', False, dev_state(paired=True, blocked=True)),
            ('forgotten', False, None),
            ('reattached', True, dev_state(paired=True)),
        ]
        for name, attached, state in cases:
            with self.subTest(name):
                btctl, scan = Mock(), Mock()
                bt_state = Mock(return_value=state)
                with mocked(keyboard_attached=Mock(return_value=attached),
                            bt_state=bt_state, btctl=btctl,
                            scan_for_keyboard=scan):
                    keyboard_bt.connect_paired(MAC)
                btctl.assert_not_called()
                scan.assert_not_called()
                if attached:
                    bt_state.assert_not_called()

    def test_connect_paired_scans_then_connects(self):
        status = {'connected': False}

        def fake_state(mac, abort=None):
            return dev_state(paired=True, connected=status['connected'])

        def fake_btctl(*args, timeout=10, abort=None):
            if args[0] == 'connect':
                status['connected'] = True
            return bt_result('')

        btctl = Mock(side_effect=fake_btctl)
        scan = Mock(return_value=True)
        with mocked(keyboard_attached=Mock(return_value=False),
                    bt_state=fake_state, link_ready=Mock(return_value=True),
                    scan_for_keyboard=scan, btctl=btctl):
            keyboard_bt.connect_paired(MAC)
        btctl.assert_called_once_with('connect', MAC, timeout=15, abort=None)
        scan.assert_called_once()

    def test_connect_paired_existing_link_binds_hid_or_retries(self):
        dev, driver = self._hid_root(bound=False)
        keyboard_bt.save_unbound({(MAC, dev.name)})

        def fake_bind(mac):
            (dev / 'driver').symlink_to(driver)
            return True

        bind, btctl = Mock(side_effect=fake_bind), Mock()
        with mocked(keyboard_attached=Mock(return_value=False),
                    bt_state=Mock(return_value=dev_state(paired=True,
                                                         connected=True)),
                    bind_keyboard_hid=bind, btctl=btctl):
            keyboard_bt.connect_paired(MAC, window=5.0)
            bind.assert_called_once_with(MAC)
            btctl.assert_not_called()
            self.assertTrue(keyboard_bt.link_ready(MAC, timeout=0.0))

        # The link is up but no HID device appears: retry probing until
        # the window runs out without trying a connect.
        clock = {'now': 0.0}

        def slow_link_ready(mac, timeout=6.0, abort=None):
            clock['now'] += timeout
            return False

        bind, btctl = Mock(), Mock()
        with mocked(keyboard_attached=Mock(return_value=False),
                    bt_state=Mock(return_value=dev_state(paired=True,
                                                         connected=True)),
                    bind_keyboard_hid=bind, link_ready=slow_link_ready,
                    btctl=btctl), \
                patch.object(keyboard_bt.time, 'sleep'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']):
            keyboard_bt.connect_paired(MAC, window=20.0)
        btctl.assert_not_called()
        self.assertEqual(bind.call_count, 3)

    def test_connect_paired_polls_and_limits_in_progress_attempts(self):
        def run_loop(reply, scan_advance, window):
            clock = {'now': 0.0}

            def fake_scan(mac, seconds, abort=None):
                clock['now'] += scan_advance
                return False

            scan = Mock(side_effect=fake_scan)
            connect_now = Mock(return_value=reply)
            run = Mock()
            with mocked(keyboard_attached=Mock(return_value=False),
                        bt_state=Mock(return_value=dev_state(paired=True)),
                        scan_for_keyboard=scan, connect_now=connect_now,
                        link_ready=Mock(return_value=False)), \
                    patch.object(keyboard_bt.time, 'sleep'), \
                    patch.object(keyboard_bt.time, 'monotonic',
                                 side_effect=lambda: clock['now']), \
                    patch.object(keyboard_bt.subprocess, 'run', run):
                keyboard_bt.connect_paired(MAC, window=window)
            run.assert_not_called()
            return scan, connect_now

        scan, connect_now = run_loop('failed', 1.0, 5.0)
        self.assertEqual((scan.call_count, connect_now.call_count), (5, 5))
        scan, connect_now = run_loop('in-progress', 10.0, 200.0)
        self.assertEqual(connect_now.call_count,
                         keyboard_bt.MAX_IN_PROGRESS_ATTEMPTS)

    def test_auto_pair_scans_pairs_trusts_and_records(self):
        scan = Mock(return_value=True)
        identity = Mock(return_value=True)
        pair = Mock(return_value=(True, 'Pairing successful\n'))
        verified = Mock(return_value=True)
        btctl = Mock(return_value=bt_result(''))
        with mocked(wait_powered=Mock(return_value=True),
                    keyboard_attached=Mock(return_value=True),
                    bt_state=Mock(side_effect=[None, dev_state()]),
                    scan_for_keyboard=scan, bt_identity_ok=identity,
                    pair_keyboard=pair, keyboard_hid_verified=verified,
                    btctl=btctl):
            self.assertTrue(keyboard_bt.auto_pair(MAC, require_attached=True))
        scan.assert_called_once_with(MAC, keyboard_bt.SCAN_SLICE_SECONDS, None,
                                     require_attached=True)
        identity.assert_called_once_with(MAC, None)
        pair.assert_called_once_with(MAC, abort=None)
        verified.assert_called_once_with(MAC)
        btctl.assert_called_once_with('trust', MAC, timeout=8, abort=None)
        self.assertEqual(self.provisioned_file.read_text().splitlines(), [MAC])

    def test_auto_pair_only_adopts_or_pairs_verified_identity(self):
        cases = [
            ('adopt-existing', dev_state(paired=True),
             True, True, True),
            ('reject-existing', dev_state(paired=True),
             False, False, True),
            ('reject-unpaired', dev_state(),
             False, False, True),
            ('skip-blocked', dev_state(blocked=True),
             True, False, False),
        ]
        for name, state, identity_ok, expected, identity_called in cases:
            with self.subTest(name):
                self.provisioned_file.unlink(missing_ok=True)
                scan, pair, btctl = Mock(), Mock(), Mock()
                identity = Mock(return_value=identity_ok)
                with mocked(wait_powered=Mock(return_value=True),
                            keyboard_attached=Mock(return_value=True),
                            bt_state=Mock(return_value=state),
                            scan_for_keyboard=scan, bt_identity_ok=identity,
                            pair_keyboard=pair, btctl=btctl,
                            keyboard_hid_verified=Mock()):
                    result = keyboard_bt.auto_pair(MAC, require_attached=True)
                self.assertEqual(result, expected)
                scan.assert_not_called()
                pair.assert_not_called()
                btctl.assert_not_called()
                if identity_called:
                    identity.assert_called_once_with(MAC, None)
                else:
                    identity.assert_not_called()
                self.assertEqual(keyboard_bt.load_provisioned(),
                                 {MAC} if name == 'adopt-existing' else set())

    def test_auto_pair_failures_never_trust_or_provision(self):
        # A bond whose HID device is not the keyboard is removed again.
        btctl = Mock(return_value=bt_result(''))
        with mocked(wait_powered=Mock(return_value=True),
                    keyboard_attached=Mock(return_value=True),
                    bt_state=Mock(return_value=dev_state()),
                    scan_for_keyboard=Mock(),
                    bt_identity_ok=Mock(return_value=True),
                    pair_keyboard=Mock(
                        return_value=(True, 'Pairing successful\n')),
                    keyboard_hid_verified=Mock(return_value=False),
                    btctl=btctl):
            self.assertFalse(keyboard_bt.auto_pair(MAC, require_attached=True))
        btctl.assert_called_once_with('remove', MAC, timeout=8)
        self.assertEqual(keyboard_bt.load_provisioned(), set())
        self.assertFalse(self.provisioned_file.exists())

        # A failed pair is not remembered either.
        pair, btctl = Mock(return_value=(False, 'AuthenticationFailed')), Mock()
        with mocked(wait_powered=Mock(return_value=True),
                    keyboard_attached=Mock(return_value=True),
                    bt_state=Mock(side_effect=[None, dev_state()]),
                    scan_for_keyboard=Mock(return_value=True),
                    bt_identity_ok=Mock(return_value=True),
                    pair_keyboard=pair, btctl=btctl):
            self.assertFalse(keyboard_bt.auto_pair(MAC, require_attached=True))
        pair.assert_called_once_with(MAC, abort=None)
        btctl.assert_not_called()
        self.assertFalse(self.provisioned_file.exists())

    def test_pair_keyboard_stops_once_bonded_and_hid_ready(self):
        # bluetoothctl --timeout N pair only exits when its timer fires, even
        # after "Pairing successful".  Paired alone is not enough to stop it:
        # BlueZ sets Paired before HOG is connected, and stopping there left
        # the keyboard paired without any HID input device on real hardware.
        proc = self._fake_pair_proc()
        paired_state = dev_state(paired=True)
        state = Mock(side_effect=[dev_state(), paired_state, paired_state])
        hid_ready = Mock(side_effect=[False, True])
        sleep = Mock()
        with patch.object(keyboard_bt.subprocess, 'Popen',
                          return_value=proc) as popen, \
                mocked(bt_state=state, keyboard_hid_ready=hid_ready), \
                patch.object(keyboard_bt.time, 'sleep', sleep):
            paired, output = keyboard_bt.pair_keyboard(MAC)
        self.assertTrue(paired)
        self.assertIn('Pairing successful', output)
        self.assertEqual(popen.call_args.args[0], [
            'bluetoothctl', '--timeout', str(keyboard_bt.PAIR_TIMEOUT_SECONDS),
            '--agent', 'NoInputNoOutput', 'pair', MAC])
        self.assertEqual((state.call_count, hid_ready.call_count,
                          sleep.call_count), (3, 2, 2))
        proc.terminate.assert_called_once_with()
        proc.kill.assert_not_called()

    def test_pair_keyboard_timeout_and_abort(self):
        # Timeout with Paired set but no HID device: still counts as paired
        # (auto_pair refuses to trust it without a verified HID device).
        proc = self._fake_pair_proc()
        state = Mock(return_value=dev_state(paired=True))
        sleep = Mock()
        with patch.object(keyboard_bt.subprocess, 'Popen', return_value=proc), \
                mocked(bt_state=state,
                       keyboard_hid_ready=Mock(return_value=False)), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=[0.0, 1.0, 100.0]), \
                patch.object(keyboard_bt.time, 'sleep', sleep):
            paired, _ = keyboard_bt.pair_keyboard(MAC)
        self.assertTrue(paired)
        self.assertEqual(state.call_count, 2)
        sleep.assert_called_once_with(0.5)
        proc.terminate.assert_called_once_with()
        proc.kill.assert_not_called()

        # Timeout without a pair: failure.
        proc = self._fake_pair_proc('Attempting to pair with 7C:6C:F0:B7:37:8D\n')
        state = Mock(return_value=dev_state())
        with patch.object(keyboard_bt.subprocess, 'Popen', return_value=proc), \
                mocked(bt_state=state,
                       keyboard_hid_ready=Mock(return_value=False)), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=[0.0, 1.0, 100.0]), \
                patch.object(keyboard_bt.time, 'sleep'):
            paired, detail = keyboard_bt.pair_keyboard(MAC)
        self.assertFalse(paired)
        self.assertIn('Attempting to pair', detail)
        self.assertEqual(state.call_count, 2)
        proc.terminate.assert_called_once_with()
        proc.kill.assert_not_called()

        # Abort: bluetoothctl is stopped without querying or sleeping.
        proc = self._fake_pair_proc('Attempting to pair\n')
        abort = Mock()
        abort.is_set.return_value = True
        state, hid_ready, sleep = Mock(), Mock(), Mock()
        with patch.object(keyboard_bt.subprocess, 'Popen', return_value=proc), \
                mocked(bt_state=state, keyboard_hid_ready=hid_ready), \
                patch.object(keyboard_bt.time, 'sleep', sleep):
            paired, detail = keyboard_bt.pair_keyboard(MAC, abort=abort)
        self.assertEqual((paired, detail), (False, 'aborted'))
        state.assert_not_called()
        hid_ready.assert_not_called()
        sleep.assert_not_called()
        proc.terminate.assert_called_once_with()

    def test_attach_worker_adopts_only_verified_unprovisioned_keyboard(self):
        # Already paired before this service saw it: remember it, keep trust.
        identity, auto_pair, btctl = Mock(return_value=True), Mock(), Mock()
        with mocked(bt_state=Mock(return_value=dev_state(paired=True)),
                    bt_identity_ok=identity, auto_pair=auto_pair, btctl=btctl):
            keyboard_bt.attach_worker(MAC)
        identity.assert_called_once_with(MAC, None)
        auto_pair.assert_not_called()
        btctl.assert_not_called()
        self.assertEqual(keyboard_bt.load_provisioned(), {MAC})

        # Same, but the peer is not the keyboard: never remember it.
        self.provisioned_file.unlink()
        identity, auto_pair, btctl = Mock(return_value=False), Mock(), Mock()
        with mocked(bt_state=Mock(return_value=dev_state(paired=True)),
                    bt_identity_ok=identity, auto_pair=auto_pair, btctl=btctl):
            keyboard_bt.attach_worker(MAC)
        auto_pair.assert_not_called()
        btctl.assert_not_called()
        self.assertEqual(keyboard_bt.load_provisioned(), set())

        # Provisioned addresses are left to the user; blocked ones untouched.
        keyboard_bt.mark_provisioned(MAC)
        state, auto_pair = Mock(), Mock()
        with mocked(bt_state=state, auto_pair=auto_pair):
            keyboard_bt.attach_worker(MAC)
        state.assert_not_called()
        auto_pair.assert_not_called()
        auto_pair = Mock()
        with mocked(bt_state=Mock(return_value=dev_state(blocked=True)),
                    auto_pair=auto_pair):
            keyboard_bt.attach_worker(OTHER_MAC)
        auto_pair.assert_not_called()
        self.assertEqual(keyboard_bt.load_provisioned(), {MAC})

    def test_attach_worker_pairs_and_unbinds_only_while_attached(self):
        auto_pair, unbind = Mock(return_value=True), Mock()
        with mocked(bt_state=Mock(return_value=None), auto_pair=auto_pair,
                    keyboard_attached=Mock(return_value=True),
                    unbind_keyboard_hid=unbind):
            keyboard_bt.attach_worker(MAC)
        auto_pair.assert_called_once_with(MAC, require_attached=True,
                                          abort=None)
        unbind.assert_called_once_with(MAC)

        # Stopped (detached) right after pairing: leave the HID bound.
        abort = Mock()
        abort.is_set.side_effect = [False, True]
        unbind = Mock()
        with mocked(bt_state=Mock(return_value=None),
                    auto_pair=Mock(return_value=True),
                    keyboard_attached=Mock(return_value=True),
                    unbind_keyboard_hid=unbind):
            keyboard_bt.attach_worker(MAC, abort)
        unbind.assert_not_called()

        # Keyboard already taken off when pairing returned.
        unbind = Mock()
        with mocked(bt_state=Mock(return_value=None),
                    auto_pair=Mock(return_value=True),
                    keyboard_attached=Mock(return_value=False),
                    unbind_keyboard_hid=unbind):
            keyboard_bt.attach_worker(MAC)
        unbind.assert_not_called()

    def test_detach_worker_auto_pairs_unprovisioned_keyboard(self):
        auto_pair, connect = Mock(return_value=True), Mock()
        with mocked(load_addr=Mock(return_value=MAC),
                    wait_powered=Mock(return_value=True),
                    bt_state=Mock(side_effect=[None, dev_state(paired=True)]),
                    auto_pair=auto_pair, connect_paired=connect):
            keyboard_bt.detach_worker()
        auto_pair.assert_called_once_with(MAC, require_attached=False,
                                          abort=None)
        connect.assert_called_once_with(MAC, abort=None)

    def test_detach_worker_respects_forgotten_and_blocked_keyboards(self):
        keyboard_bt.mark_provisioned(MAC)
        auto_pair, connect, btctl = Mock(), Mock(), Mock()
        with mocked(load_addr=Mock(return_value=MAC),
                    wait_powered=Mock(return_value=True),
                    bt_state=Mock(return_value=None),
                    auto_pair=auto_pair, connect_paired=connect,
                    btctl=btctl):
            keyboard_bt.detach_worker()
        auto_pair.assert_not_called()
        connect.assert_not_called()
        btctl.assert_not_called()

        auto_pair, connect, btctl = Mock(), Mock(), Mock()
        with mocked(load_addr=Mock(return_value=MAC),
                    wait_powered=Mock(return_value=True),
                    bt_state=Mock(return_value=dev_state(paired=True,
                                                         blocked=True)),
                    auto_pair=auto_pair, connect_paired=connect,
                    btctl=btctl):
            keyboard_bt.detach_worker()
        auto_pair.assert_not_called()
        connect.assert_not_called()
        btctl.assert_not_called()

    def test_detach_worker_connects_or_restores_linked_keyboard(self):
        connect = Mock()
        with mocked(load_addr=Mock(return_value=MAC),
                    wait_powered=Mock(return_value=True),
                    bt_state=Mock(return_value=dev_state(paired=True)),
                    bt_identity_ok=Mock(return_value=True),
                    connect_paired=connect):
            keyboard_bt.detach_worker()
        connect.assert_called_once_with(MAC, abort=None)

        connect, bind = Mock(), Mock()
        with mocked(load_addr=Mock(return_value=MAC),
                    wait_powered=Mock(return_value=True),
                    bt_state=Mock(return_value=dev_state(paired=True,
                                                         connected=True)),
                    bt_identity_ok=Mock(return_value=True),
                    connect_paired=connect, bind_keyboard_hid=bind):
            keyboard_bt.detach_worker()
        connect.assert_not_called()
        bind.assert_called_once_with(MAC)

    def test_detach_worker_does_not_bind_after_abort(self):
        abort = Mock()
        abort.is_set.side_effect = [False, True]
        connect, bind = Mock(), Mock()
        with mocked(load_addr=Mock(return_value=MAC),
                    wait_powered=Mock(return_value=True),
                    bt_state=Mock(return_value=dev_state(paired=True,
                                                         connected=True)),
                    bt_identity_ok=Mock(return_value=True),
                    connect_paired=connect, bind_keyboard_hid=bind):
            keyboard_bt.detach_worker(abort)
        connect.assert_not_called()
        bind.assert_not_called()

    def test_main_unbinds_on_attach_guard_and_restores_on_detach(self):
        dev, driver = self._hid_root()
        serial = self._serial()
        probe = self.root / 'hid/drivers_probe'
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
        start_worker, stop_worker = Mock(), Mock()
        with mocked(SERIAL_DEVICES=self.root / 'serial',
                    start_worker=start_worker, stop_worker=stop_worker), \
                patch.object(keyboard_bt, 'log'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']), \
                patch.object(keyboard_bt.time, 'sleep', side_effect=fake_sleep):
            with self.assertRaises(KeyboardInterrupt):
                keyboard_bt.main()
        self.assertTrue(seen.get('guard_unbound'))
        self.assertTrue(seen.get('restored_on_detach'))
        self.assertTrue(seen.get('unbound_empty'))
        self.assertEqual((self.persist_dir / 'addr').read_text().strip(), MAC)
        start_worker.assert_called_once_with()
        self.assertTrue(stop_worker.called)

    def test_main_starts_attach_worker_for_unprovisioned_keyboard(self):
        dev, _ = self._hid_root()
        self._serial()
        clock = {'now': 0.0}

        def fake_sleep(seconds):
            clock['now'] += 0.5
            raise KeyboardInterrupt

        start_worker, stop_worker = Mock(), Mock()
        with mocked(SERIAL_DEVICES=self.root / 'serial',
                    start_worker=start_worker, stop_worker=stop_worker), \
                patch.object(keyboard_bt, 'log'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']), \
                patch.object(keyboard_bt.time, 'sleep', side_effect=fake_sleep):
            with self.assertRaises(KeyboardInterrupt):
                keyboard_bt.main()
        start_worker.assert_called_once_with(attach_mac=MAC)
        self.assertEqual(keyboard_bt.load_provisioned(), set())
        self.assertEqual(keyboard_bt.load_unbound(), {(MAC, dev.name)})

    def test_main_backs_off_idle_reconnect_retries(self):
        # While the keyboard is away, reconnect checks must space out
        # (20, 40, 80, 160, 300, 300 s, ...) instead of scanning non-stop.
        self._serial(attached=False)
        clock = {'now': 0.0}
        starts = []

        def fake_sleep(seconds):
            clock['now'] += 1.0
            if clock['now'] > 950:
                raise KeyboardInterrupt

        def fake_start(attach_mac=None):
            starts.append((clock['now'], attach_mac))

        with mocked(SERIAL_DEVICES=self.root / 'serial',
                    start_worker=Mock(side_effect=fake_start),
                    stop_worker=Mock(), bind_keyboard_hid=Mock(),
                    bt_state=Mock(return_value=dev_state(paired=True))), \
                patch.object(keyboard_bt, 'log'), \
                patch.object(keyboard_bt.time, 'monotonic',
                             side_effect=lambda: clock['now']), \
                patch.object(keyboard_bt.time, 'sleep', side_effect=fake_sleep):
            with self.assertRaises(KeyboardInterrupt):
                keyboard_bt.main()
        self.assertEqual(starts, [(0.0, None), (20.0, None), (60.0, None),
                                  (140.0, None), (300.0, None), (600.0, None),
                                  (900.0, None)])

    def test_stop_worker_aborts_and_joins_running_worker(self):
        started = threading.Event()
        stopped = threading.Event()

        def fake_attach(mac, abort):
            started.set()
            while not abort.is_set():
                time.sleep(0.01)
            stopped.set()

        with mocked(attach_worker=fake_attach):
            keyboard_bt.start_worker(attach_mac=MAC)
            self.assertTrue(started.wait(2.0))
            self.assertTrue(keyboard_bt.worker_running())
            keyboard_bt.stop_worker()
            self.assertFalse(keyboard_bt.worker_running())
            self.assertTrue(stopped.is_set())
        self.assertIsNone(keyboard_bt._worker_abort)
        self.assertIsNone(keyboard_bt._worker_thread)

    def test_wait_powered_stops_on_abort(self):
        abort = Mock()
        abort.is_set.side_effect = [False, True]
        powered, sleep = Mock(return_value=False), Mock()
        with mocked(bt_powered=powered), \
                patch.object(keyboard_bt.time, 'sleep', sleep):
            self.assertFalse(keyboard_bt.wait_powered(15.0, abort))
        powered.assert_called_once_with(abort)
        sleep.assert_called_once_with(0.5)


if __name__ == '__main__':
    unittest.main()
