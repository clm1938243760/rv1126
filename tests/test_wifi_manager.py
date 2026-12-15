from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gadget_msc_printer.config import AppConfig
from gadget_msc_printer.wifi_manager import WifiError, WifiManager, parse_nmcli_integer, split_nmcli_line


class StubRunner:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        key = tuple(command[1:])
        outputs = {
            ("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"):
                "wlan0:wifi:connected:Xiaomi14\neth0:ethernet:connected:Wired\n",
            ("-t", "-f", "WIFI", "general"): "enabled\n",
            ("-t", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"):
                "Xiaomi14:802-11-wireless:yes\nWired:802-3-ethernet:yes\n",
            ("-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY", "device", "show", "wlan0"):
                "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:Xiaomi14\nIP4.ADDRESS[1]:10.119.184.41/24\nIP4.GATEWAY:10.119.184.80\n",
            ("-g", "802-11-wireless.ssid,connection.autoconnect", "connection", "show", "Xiaomi14"):
                "Xiaomi14\nyes\n",
            (
                "-t",
                "-f",
                "ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns",
                "connection",
                "show",
                "Xiaomi14",
            ): "ipv4.method:auto\nipv4.addresses:\nipv4.gateway:\nipv4.dns:223.5.5.5\n",
            ("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ,CHAN", "device", "wifi", "list", "ifname", "wlan0"):
                "*:Xiaomi14:78:WPA2:5180 MHz:36\n:Guest\\:Lab:52:--:2412 MHz:1\n",
        }
        if key[:2] == ("connection", "modify"):
            return subprocess.CompletedProcess(command, 0, "modified", "")
        if key not in outputs:
            return subprocess.CompletedProcess(command, 10, "", "unexpected command")
        return subprocess.CompletedProcess(command, 0, outputs[key], "")


class WifiManagerTests(unittest.TestCase):
    def test_nmcli_escaped_fields_are_parsed(self) -> None:
        self.assertEqual(split_nmcli_line(r"wifi\:lab:WPA2\\WPA3"), ["wifi:lab", "WPA2\\WPA3"])
        self.assertEqual(parse_nmcli_integer("2412 MHz"), 2412)

    def test_status_and_scan_do_not_expose_secrets(self) -> None:
        runner = StubRunner()
        manager = WifiManager(runner)
        status = manager.status()

        self.assertTrue(status["available"])
        self.assertTrue(status["connected"])
        self.assertEqual(status["ssid"], "Xiaomi14")
        self.assertEqual(status["addresses"], ["10.119.184.41/24"])
        self.assertEqual(status["signal"], 78)
        self.assertEqual(status["ipv4_mode"], "dhcp")
        self.assertEqual(status["dns"], ["223.5.5.5"])
        networks = manager.scan("wlan0", rescan=False)
        self.assertEqual(networks[1]["ssid"], "Guest:Lab")
        self.assertNotIn("password", status)

    def test_secret_is_removed_from_nmcli_error(self) -> None:
        secret = "secret-password"

        def runner(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(command, 10, "", f"invalid password {secret}")

        manager = WifiManager(runner)
        with self.assertRaises(WifiError) as caught:
            manager._run(["device", "wifi", "connect", "test", "password", secret], secrets=(secret,))
        self.assertNotIn(secret, str(caught.exception))

    def test_invalid_device_and_ssid_are_rejected(self) -> None:
        manager = WifiManager(StubRunner())
        with self.assertRaises(ValueError):
            manager.scan("wlan0;reboot", rescan=False)
        with self.assertRaises(ValueError):
            manager.connect("bad\nssid", device="wlan0")

    def test_ethernet_status_reads_iproute_json(self) -> None:
        def runner(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            outputs = {
                ("ip", "-j", "address", "show"):
                    '[{"ifname":"eth0","link_type":"ether","operstate":"UP",'
                    '"flags":["UP","LOWER_UP"],"address":"00:11:22:33:44:55",'
                    '"addr_info":[{"family":"inet","local":"198.51.100.144","prefixlen":24,"dynamic":true}]}]',
                ("ip", "-j", "route", "show", "default"):
                    '[{"dst":"default","gateway":"198.51.100.1","dev":"eth0"}]',
                ("resolvectl", "dns", "eth0"): "Link 2 (eth0): 198.51.100.1 223.5.5.5\n",
            }
            output = outputs.get(tuple(command))
            if output is None:
                return subprocess.CompletedProcess(command, 1, "", "unexpected command")
            return subprocess.CompletedProcess(command, 0, output, "")

        status = WifiManager(runner).ethernet_status()
        self.assertTrue(status["connected"])
        self.assertEqual(status["device"], "eth0")
        self.assertEqual(status["addresses"], ["198.51.100.144/24"])
        self.assertEqual(status["mac"], "00:11:22:33:44:55")
        self.assertEqual(status["ipv4_mode"], "dhcp")
        self.assertEqual(status["dns"], ["198.51.100.1", "223.5.5.5"])

    def test_ethernet_static_ipv4_writes_isolated_networkd_profile(self) -> None:
        def runner(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            outputs = {
                ("ip", "-j", "address", "show"):
                    '[{"ifname":"eth0","link_type":"ether","operstate":"UP",'
                    '"flags":["UP","LOWER_UP"],"address":"00:11:22:33:44:55",'
                    '"addr_info":[{"family":"inet","local":"198.51.100.144","prefixlen":24,"dynamic":true}]}]',
                ("ip", "-j", "route", "show", "default"):
                    '[{"dst":"default","gateway":"198.51.100.1","dev":"eth0"}]',
                ("resolvectl", "dns", "eth0"): "Link 2 (eth0): 198.51.100.1\n",
            }
            output = outputs.get(tuple(command))
            if output is None:
                return subprocess.CompletedProcess(command, 1, "", "unexpected command")
            return subprocess.CompletedProcess(command, 0, output, "")

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "05-gateway-ethernet.network"
            manager = WifiManager(runner, path)
            configuration = manager.configure_ipv4(
                "ethernet",
                "manual",
                "198.51.100.88",
                24,
                "198.51.100.1",
                ["198.51.100.1", "223.5.5.5"],
                "eth0",
            )
            profile = path.read_text(encoding="utf-8")

        self.assertEqual(configuration["backend"], "networkd")
        self.assertIn("Address=198.51.100.88/24", profile)
        self.assertIn("DNS=198.51.100.1 223.5.5.5", profile)
        self.assertIn("Gateway=198.51.100.1", profile)

    def test_wifi_static_ipv4_modifies_current_profile(self) -> None:
        runner = StubRunner()
        manager = WifiManager(runner)
        configuration = manager.configure_ipv4(
            "wifi",
            "manual",
            "10.119.184.50",
            24,
            "10.119.184.80",
            ["223.5.5.5"],
            "wlan0",
        )

        self.assertEqual(configuration["backend"], "networkmanager")
        command = next(item for item in runner.commands if item[1:3] == ["connection", "modify"])
        self.assertIn("10.119.184.50/24", command)
        self.assertIn("223.5.5.5", command)

    def test_static_ipv4_rejects_gateway_outside_subnet(self) -> None:
        with self.assertRaisesRegex(ValueError, "same subnet"):
            WifiManager._validate_ipv4_settings(
                "manual",
                "198.51.100.88",
                24,
                "192.168.21.1",
                ["223.5.5.5"],
            )

    def test_hotspot_status_reports_clients_without_password(self) -> None:
        def runner(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
            outputs = {
                ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"):
                    "wlan0:wifi:connected:Xiaomi14\nwlan1:wifi:connected:gmp-hotspot\n",
                ("nmcli", "-t", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"):
                    "Xiaomi14:802-11-wireless:yes\ngmp-hotspot:802-11-wireless:no\n",
                ("nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"):
                    "Xiaomi14:802-11-wireless:wlan0\ngmp-hotspot:802-11-wireless:wlan1\n",
                ("iw", "dev", "wlan1", "station", "dump"):
                    "Station aa:bb:cc:dd:ee:ff (on wlan1)\n\tsignal: -42 dBm\n",
            }
            output = outputs.get(tuple(command))
            if output is None:
                return subprocess.CompletedProcess(command, 1, "", "unexpected command")
            return subprocess.CompletedProcess(command, 0, output, "")

        status = WifiManager(runner).hotspot_status(AppConfig().hotspot)
        self.assertTrue(status["active"])
        self.assertEqual(status["clients"], 1)
        self.assertNotIn("password", status)

    def test_idle_hotspot_is_automatically_disabled(self) -> None:
        class HotspotRunner:
            def __init__(self) -> None:
                self.active = True

            def __call__(self, command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
                key = tuple(command)
                if key == ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"):
                    output = "wlan0:wifi:disconnected:\nwlan1:wifi:connected:gmp-hotspot\n"
                elif key == ("nmcli", "-t", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"):
                    output = "gmp-hotspot:802-11-wireless:no\n"
                elif key == ("nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"):
                    output = "gmp-hotspot:802-11-wireless:wlan1\n" if self.active else ""
                elif key == ("iw", "dev", "wlan1", "station", "dump"):
                    output = ""
                elif key == ("nmcli", "connection", "down", "gmp-hotspot"):
                    self.active = False
                    output = "deactivated"
                else:
                    return subprocess.CompletedProcess(command, 1, "", "unexpected command")
                return subprocess.CompletedProcess(command, 0, output, "")

        config = AppConfig().hotspot
        config.idle_timeout_minutes = 1
        runner = HotspotRunner()
        manager = WifiManager(runner)
        manager._hotspot_started_at = 1.0
        with patch("gadget_msc_printer.wifi_manager.time.monotonic", return_value=62.0):
            status = manager.enforce_hotspot_idle(config)
        self.assertTrue(status["auto_disabled"])
        self.assertFalse(status["active"])
        self.assertFalse(runner.active)

    def test_connect_cleans_stale_profiles_and_activates_by_uuid(self) -> None:
        class ConnectRunner:
            def __init__(self) -> None:
                self.commands: list[list[str]] = []
                self.connected = False
                self.deleted: list[str] = []

            def __call__(self, command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
                self.commands.append(command)
                if command[0] == "rfkill":
                    return subprocess.CompletedProcess(command, 0, "", "")
                args = command[1:]
                if args == ["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"]:
                    state = "connected:WHTJ2" if self.connected else "disconnected:"
                    return subprocess.CompletedProcess(
                        command, 0, f"wlan0:wifi:{state}\nwlan1:wifi:connected:gmp-hotspot\n", ""
                    )
                if args == ["-t", "-f", "WIFI", "general"]:
                    return subprocess.CompletedProcess(command, 0, "enabled\n", "")
                if args == ["radio", "wifi", "on"] or args[:3] == ["device", "wifi", "rescan"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if args == ["-t", "-f", "UUID,NAME,TYPE,AUTOCONNECT", "connection", "show"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        "11111111-1111-1111-1111-111111111111:WHTJ2:802-11-wireless:yes\n"
                        "22222222-2222-2222-2222-222222222222:WHTJ2 1:802-11-wireless:yes\n"
                        "33333333-3333-3333-3333-333333333333:gmp-hotspot:802-11-wireless:yes\n",
                        "",
                    )
                if args[:3] == ["connection", "delete", "uuid"]:
                    self.deleted.append(args[3])
                    return subprocess.CompletedProcess(command, 0, "deleted", "")
                if args[:2] == ["connection", "add"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        "Connection 'WHTJ2' (aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee) successfully added.\n",
                        "",
                    )
                if args[:2] == ["connection", "modify"]:
                    return subprocess.CompletedProcess(command, 0, "modified", "")
                if args[:3] == ["connection", "up", "uuid"]:
                    self.connected = True
                    return subprocess.CompletedProcess(command, 0, "activated", "")
                if args == ["-t", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"]:
                    return subprocess.CompletedProcess(command, 0, "WHTJ2:802-11-wireless:yes\n", "")
                if args == ["-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY", "device", "show", "wlan0"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:WHTJ2\nIP4.ADDRESS[1]:192.168.1.55/24\nIP4.GATEWAY:192.168.1.1\n",
                        "",
                    )
                if args == ["-g", "802-11-wireless.ssid,connection.autoconnect", "connection", "show", "WHTJ2"]:
                    return subprocess.CompletedProcess(command, 0, "WHTJ2\nyes\n", "")
                if args == ["-t", "-f", "ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns", "connection", "show", "WHTJ2"]:
                    return subprocess.CompletedProcess(command, 0, "ipv4.method:auto\nipv4.addresses:\nipv4.gateway:\nipv4.dns:\n", "")
                if args == ["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ,CHAN", "device", "wifi", "list", "ifname", "wlan0"]:
                    return subprocess.CompletedProcess(command, 0, "*:WHTJ2:85:WPA2:2437 MHz:6\n", "")
                return subprocess.CompletedProcess(command, 1, "", f"unexpected: {command}")

        runner = ConnectRunner()
        manager = WifiManager(runner)
        status = manager.connect("WHTJ2", "tjhccggsss", device="wlan0", autoconnect=True)
        self.assertTrue(status["connected"])
        self.assertEqual(status["ssid"], "WHTJ2")
        self.assertEqual(
            runner.deleted,
            ["11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"],
        )
        modify_cmd = next(
            cmd for cmd in runner.commands if cmd[1:4] == ["connection", "modify", "uuid"] and "wifi-sec.key-mgmt" in cmd
        )
        self.assertIn("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", modify_cmd)
        self.assertIn("wpa-psk", modify_cmd)
        self.assertIn("tjhccggsss", modify_cmd)
        up_cmd = next(cmd for cmd in runner.commands if cmd[1:4] == ["connection", "up", "uuid"])
        self.assertIn("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", up_cmd)

    def test_connect_single_radio_stops_hotspot_before_connecting(self) -> None:
        class SingleRadioRunner:
            def __init__(self) -> None:
                self.hotspot_up = True
                self.connected = False
                self.commands: list[list[str]] = []

            def __call__(self, command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
                self.commands.append(command)
                if command[0] == "rfkill":
                    return subprocess.CompletedProcess(command, 0, "", "")
                args = command[1:]
                if args == ["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"]:
                    if self.connected:
                        line = "wlan0:wifi:connected:WHTJ2\n"
                    elif self.hotspot_up:
                        line = "wlan0:wifi:connected:gmp-hotspot\n"
                    else:
                        line = "wlan0:wifi:disconnected:\n"
                    return subprocess.CompletedProcess(command, 0, line, "")
                if args == ["connection", "down", "gmp-hotspot"]:
                    self.hotspot_up = False
                    return subprocess.CompletedProcess(command, 0, "down", "")
                if args in (["radio", "wifi", "on"],) or args[:3] == ["device", "wifi", "rescan"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if args == ["-t", "-f", "UUID,NAME,TYPE,AUTOCONNECT", "connection", "show"]:
                    return subprocess.CompletedProcess(
                        command, 0, "33333333-3333-3333-3333-333333333333:gmp-hotspot:802-11-wireless:yes\n", ""
                    )
                if args[:2] == ["connection", "add"]:
                    return subprocess.CompletedProcess(
                        command, 0, "Connection 'WHTJ2' (12345678-1234-1234-1234-1234567890ab) successfully added.\n", ""
                    )
                if args[:2] == ["connection", "modify"]:
                    return subprocess.CompletedProcess(command, 0, "ok", "")
                if args[:3] == ["connection", "up", "uuid"]:
                    self.connected = True
                    return subprocess.CompletedProcess(command, 0, "ok", "")
                if args == ["-t", "-f", "WIFI", "general"]:
                    return subprocess.CompletedProcess(command, 0, "enabled\n", "")
                if args == ["-t", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"]:
                    return subprocess.CompletedProcess(command, 0, "WHTJ2:802-11-wireless:yes\n", "")
                if args == ["-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY", "device", "show", "wlan0"]:
                    return subprocess.CompletedProcess(
                        command, 0, "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:WHTJ2\nIP4.ADDRESS[1]:192.168.1.99/24\nIP4.GATEWAY:192.168.1.1\n", ""
                    )
                if args == ["-g", "802-11-wireless.ssid,connection.autoconnect", "connection", "show", "WHTJ2"]:
                    return subprocess.CompletedProcess(command, 0, "WHTJ2\nyes\n", "")
                if args == ["-t", "-f", "ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns", "connection", "show", "WHTJ2"]:
                    return subprocess.CompletedProcess(command, 0, "ipv4.method:auto\nipv4.addresses:\nipv4.gateway:\nipv4.dns:\n", "")
                if args == ["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ,CHAN", "device", "wifi", "list", "ifname", "wlan0"]:
                    return subprocess.CompletedProcess(command, 0, "*:WHTJ2:80:WPA2:2412 MHz:1\n", "")
                return subprocess.CompletedProcess(command, 1, "", f"unexpected: {command}")

        runner = SingleRadioRunner()
        manager = WifiManager(runner)
        status = manager.connect("WHTJ2", "tjhccggsss")
        self.assertTrue(status["connected"])
        self.assertFalse(runner.hotspot_up)
        self.assertIn(["nmcli", "connection", "down", "gmp-hotspot"], runner.commands)

    def test_hotspot_falls_back_to_wlan0_and_unblocks_rfkill_on_single_radio(self) -> None:
        class SingleRadioHotspotRunner:
            def __init__(self) -> None:
                self.radio_on = False
                self.unblocked = False
                self.configured = False
                self.active = False
                self.commands: list[list[str]] = []

            def __call__(self, command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
                self.commands.append(command)
                if command == ["rfkill", "unblock", "wifi"]:
                    self.unblocked = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command == ["iw", "dev", "wlan0", "station", "dump"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                args = command[1:]
                if args == ["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"]:
                    if self.active:
                        line = "wlan0:wifi:connected:gmp-hotspot\n"
                    elif self.radio_on and self.unblocked:
                        line = "wlan0:wifi:disconnected:\n"
                    else:
                        line = "wlan0:wifi:unavailable:\n"
                    return subprocess.CompletedProcess(command, 0, line, "")
                if args == ["-t", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"]:
                    out = "gmp-hotspot:802-11-wireless:no\n" if self.configured else ""
                    return subprocess.CompletedProcess(command, 0, out, "")
                if args == ["-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"]:
                    out = "gmp-hotspot:802-11-wireless:wlan0\n" if self.active else ""
                    return subprocess.CompletedProcess(command, 0, out, "")
                if args == ["radio", "wifi", "on"]:
                    self.radio_on = True
                    return subprocess.CompletedProcess(command, 0, "", "")
                if args[:2] == ["connection", "add"]:
                    self.configured = True
                    return subprocess.CompletedProcess(command, 0, "added", "")
                if args[:2] == ["connection", "modify"]:
                    return subprocess.CompletedProcess(command, 0, "ok", "")
                if args == ["connection", "up", "gmp-hotspot", "ifname", "wlan0"]:
                    self.active = True
                    return subprocess.CompletedProcess(command, 0, "up", "")
                return subprocess.CompletedProcess(command, 1, "", f"unexpected: {command}")

        runner = SingleRadioHotspotRunner()
        manager = WifiManager(runner)
        config = AppConfig().hotspot
        self.assertEqual(config.device, "wlan1")

        initial = manager.hotspot_status(config)
        self.assertTrue(initial["available"])
        self.assertEqual(initial["device"], "wlan0")

        started = manager.set_hotspot(config, True)
        self.assertTrue(started["active"])
        self.assertEqual(started["device"], "wlan0")
        self.assertIn(["rfkill", "unblock", "wifi"], runner.commands)
        self.assertIn(["nmcli", "connection", "up", "gmp-hotspot", "ifname", "wlan0"], runner.commands)
        modify_cmd = next(cmd for cmd in runner.commands if cmd[:3] == ["nmcli", "connection", "modify"])
        self.assertIn("bg", modify_cmd)
        self.assertIn("wlan0", modify_cmd)


if __name__ == "__main__":
    unittest.main()
