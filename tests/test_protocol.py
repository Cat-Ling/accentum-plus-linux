"""Unit tests for ACCENTUM Plus GAIA v3 protocol codecs and battery alerts."""

import math
import tempfile
import unittest
from pathlib import Path

from accentum_plus.config import AppConfig
from accentum_plus.eq_import import export_profiles_json, import_eq_file
from accentum_plus.notifications import BatteryNotifier
from accentum_plus.profiles import ProfileStore, SoundProfile, resolve_reset_target
from accentum_plus.protocol import (
    GAIA_ERROR_NAMES,
    PDU_NOTIFICATION,
    SENN_GET_ANC_MODES,
    SENN_GET_BATTERY,
    SENN_GET_CHARGING,
    SENN_GET_TOUCH_LOCK,
    VENDOR_SENNHEISER,
    AntiWindMode,
    ChargingState,
    GaiaFrame,
    GaiaFrameParser,
    HeadsetState,
    SoundMode,
    apply_notification,
    decode_anc_modes,
    decode_battery,
    decode_charging,
    decode_eq_all_gains,
    decode_eq_config,
    decode_fw_version,
    decode_paired_entry,
    decode_timer_seconds,
    encode_anc_modes,
    encode_device_name,
    encode_eq_band,
    encode_frame,
    encode_timer_seconds,
    make_cmd_word,
    validate_profile_name,
)
from accentum_plus.tray import ID_BASS_BOOST, build_menu_spec


class ProtocolTests(unittest.TestCase):
    def test_frame_roundtrip_and_checksum_resync(self) -> None:
        raw = b"\x00\x11" + encode_frame(VENDOR_SENNHEISER, 0x0603, flags=1) + encode_frame(
            VENDOR_SENNHEISER, 0x0703, b"\x46", flags=0
        )
        parser = GaiaFrameParser()
        # Feed split across awkward chunk boundaries
        frames = parser.feed(raw[:5]) + parser.feed(raw[5:11]) + parser.feed(raw[11:])
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].vendor, VENDOR_SENNHEISER)
        self.assertEqual(frames[0].base_cmd, 0x0603)
        self.assertEqual(frames[1].payload, b"\x46")
        self.assertEqual(decode_battery(frames[1].payload), 70)

    def test_hardware_captured_accentum_plus_payloads(self) -> None:
        self.assertEqual(decode_battery(bytes.fromhex("46")), 70)
        self.assertEqual(decode_charging(bytes.fromhex("0100")), ChargingState.CHARGING)
        self.assertEqual(decode_charging(bytes.fromhex("00")), ChargingState.UNPLUGGED)
        self.assertEqual(decode_timer_seconds(bytes.fromhex("000384")), 900)
        self.assertEqual(encode_timer_seconds(1800), bytes.fromhex("000708"))
        self.assertEqual(decode_fw_version(bytes.fromhex("000300240001")), "3.36.1")

        bands, min_db, max_db = decode_eq_config(bytes.fromhex("05c43c0000"))
        self.assertEqual((bands, min_db, max_db), (5, -6.0, 6.0))
        self.assertEqual(decode_eq_all_gains(bytes.fromhex("00f60a14ec"), 5), [0.0, -1.0, 1.0, 2.0, -2.0])
        self.assertEqual(encode_eq_band(2, -1.5), bytes.fromhex("02f1"))

        aw, comf, adap, pairs = decode_anc_modes(bytes.fromhex("010202000300"))
        self.assertEqual(aw, AntiWindMode.AUTO)
        self.assertEqual(comf, 0)
        self.assertFalse(adap)
        self.assertEqual(
            encode_anc_modes(pairs, {3: 1}),
            bytes.fromhex("010202000301"),
        )

        entry = decode_paired_entry(bytes.fromhex("00000164656c6c00"), own_index=0)
        self.assertEqual(entry.index, 0)
        self.assertTrue(entry.connected)
        self.assertTrue(entry.is_this_host)
        self.assertEqual(entry.name, "dell")

    def test_notifications_and_touch_lock_inversion(self) -> None:
        st = HeadsetState()
        # 0x1687 payload 0x01 means touch locked => touch_controls False
        touch_frame = GaiaFrame(
            vendor=VENDOR_SENNHEISER,
            feature=0x0B,
            pdu_type=PDU_NOTIFICATION,
            command_id=0x07,
            cmd_word=make_cmd_word(0x0B, PDU_NOTIFICATION, 0x07),
            payload=b"\x01",
        )
        self.assertTrue(apply_notification(st, touch_frame))
        self.assertFalse(st.touch_controls)

        bat_frame = GaiaFrame(
            vendor=VENDOR_SENNHEISER,
            feature=0x03,
            pdu_type=PDU_NOTIFICATION,
            command_id=0x03,
            cmd_word=make_cmd_word(0x03, PDU_NOTIFICATION, 0x03),
            payload=b"\x14",
        )
        self.assertTrue(apply_notification(st, bat_frame))
        self.assertEqual(st.battery_percent, 20)

        chg_frame = GaiaFrame(
            vendor=VENDOR_SENNHEISER,
            feature=0x03,
            pdu_type=PDU_NOTIFICATION,
            command_id=0x02,
            cmd_word=make_cmd_word(0x03, PDU_NOTIFICATION, 0x02),
            payload=b"\x01",
        )
        self.assertTrue(apply_notification(st, chg_frame))
        self.assertTrue(st.is_charging)

        anc_frame = GaiaFrame(
            vendor=VENDOR_SENNHEISER,
            feature=0x0D,
            pdu_type=PDU_NOTIFICATION,
            command_id=0x01,
            cmd_word=make_cmd_word(0x0D, PDU_NOTIFICATION, 0x01),
            payload=bytes.fromhex("010102000301"),
        )
        self.assertTrue(apply_notification(st, anc_frame))
        self.assertEqual(st.anc_anti_wind, AntiWindMode.MAX)
        self.assertTrue(st.anc_adaptive)
        self.assertEqual(st.noise_control_mode, "adaptive")
        self.assertEqual(HeadsetState(anc_level=0).anc_strength, 100)
        self.assertEqual(HeadsetState(anc_level=100).anc_strength, 0)

        # 5-byte live EQ notification (0x1082) updates all 5 bands
        eq5_frame = GaiaFrame(
            vendor=VENDOR_SENNHEISER,
            feature=0x08,
            pdu_type=PDU_NOTIFICATION,
            command_id=0x02,
            cmd_word=make_cmd_word(0x08, PDU_NOTIFICATION, 0x02),
            payload=bytes.fromhex("1400f60a1e"),
        )
        self.assertTrue(apply_notification(st, eq5_frame))
        self.assertEqual(st.eq_gains_db, [2.0, 0.0, -1.0, 1.0, 3.0])

        # 0x2081 personalization state notification
        pers_frame = GaiaFrame(
            vendor=VENDOR_SENNHEISER,
            feature=0x10,
            pdu_type=PDU_NOTIFICATION,
            command_id=0x01,
            cmd_word=make_cmd_word(0x10, PDU_NOTIFICATION, 0x01),
            payload=b"\x02",
        )
        self.assertTrue(apply_notification(st, pers_frame))
        self.assertEqual(st.personalization_state, 2)

        self.assertIn(0x80, GAIA_ERROR_NAMES)
        self.assertIn(0x83, GAIA_ERROR_NAMES)

    def test_strict_validation_rejects_bad_data(self) -> None:
        with self.assertRaises(ValueError):
            encode_eq_band(0, math.nan)
        with self.assertRaises(ValueError):
            encode_eq_band(0, math.inf)
        with self.assertRaises(ValueError):
            encode_eq_band(0, 6.5)
        with self.assertRaises(ValueError):
            encode_eq_band(5, 0.0)
        with self.assertRaises(ValueError):
            encode_anc_modes(((1, 0), (2, 0), (3, 0)), {99: 1})
        with self.assertRaises(ValueError):
            encode_anc_modes(((1, 0), (2, 0), (3, 0)), {1: 5})
        with self.assertRaises(ValueError):
            encode_device_name("bad\x00name")
        with self.assertRaises(ValueError):
            encode_device_name("bad\u00a0space")
        with self.assertRaises(ValueError):
            validate_profile_name("  \n  ")
        with self.assertRaises(ValueError):
            validate_profile_name("bad\u200bzero-width")
        with self.assertRaises(ValueError):
            validate_profile_name("x" * 41)
        self.assertEqual(validate_profile_name("  Late Night  "), "Late Night")


class ProfileStoreTests(unittest.TestCase):
    def test_crud_matching_and_corrupt_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            store = ProfileStore(path)

            # Built-ins present and immutable
            self.assertIsNotNone(store.find("Rock"))
            with self.assertRaises(ValueError):
                store.save("Rock", [0.0, 0.0, 0.0, 0.0, 0.0])
            with self.assertRaises(ValueError):
                store.delete("Neutral")
            with self.assertRaises(ValueError):
                store.rename("Pop", "My Pop")

            # Save, match (user profile wins over built-in if identical), rename, delete
            saved = store.save("Late Night", [1.5, 0.0, -1.0, 0.5, 2.0], bass_boost=True)
            self.assertFalse(saved.builtin)
            matched = store.find_matching([1.5, 0.0, -1.0, 0.5, 2.0], True)
            self.assertIsNotNone(matched)
            self.assertEqual(matched.name, "Late Night")
            self.assertIsNone(store.find_matching([1.5, 0.0, -1.0, 0.5, 2.0], False))

            renamed = store.rename("Late Night", "Desk Focus")
            self.assertEqual(renamed.name, "Desk Focus")

            reloaded = ProfileStore(path)
            self.assertIsNotNone(reloaded.find("Desk Focus"))
            self.assertTrue(reloaded.delete("Desk Focus"))
            self.assertIsNone(ProfileStore(path).find("Desk Focus"))

            # Corrupt file is moved aside instead of crashing
            path.write_text("{broken json", encoding="utf-8")
            recovered = ProfileStore(path)
            self.assertEqual(recovered.user_profiles(), [])
            self.assertTrue(path.with_suffix(".json.corrupt").exists())


class NotificationHysteresisTests(unittest.TestCase):
    def test_low_critical_and_hysteresis(self) -> None:
        sent = []
        notifier = BatteryNotifier(sender=sent.append)
        cfg = AppConfig(
            notifications_enabled=True,
            low_battery_threshold=20,
            critical_battery_threshold=10,
            notify_full_charge=True,
        )

        # Above threshold -> nothing
        notifier.evaluate(25, False, cfg)
        self.assertEqual(len(sent), 0)

        # Hits 20% -> low alert once
        notifier.evaluate(20, False, cfg)
        notifier.evaluate(18, False, cfg)
        self.assertEqual(len(sent), 1)
        self.assertIn("low (20%)", sent[0].summary)

        # Slight bounce below 25% does not re-trigger
        notifier.evaluate(22, False, cfg)
        notifier.evaluate(19, False, cfg)
        self.assertEqual(len(sent), 1)

        # Hits 10% -> critical alert once
        notifier.evaluate(10, False, cfg)
        notifier.evaluate(8, False, cfg)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[1].urgency, 2)

        # Plugging in resets low/crit and triggers full at 80% when battery protection is on
        notifier.evaluate(80, True, cfg, battery_protection=True)
        notifier.evaluate(80, True, cfg, battery_protection=True)
        self.assertEqual(len(sent), 3)
        self.assertIn("charged (80%)", sent[2].summary)

        # Unplugging at 20% after full charge fires low alert again
        notifier.evaluate(20, False, cfg)
        self.assertEqual(len(sent), 4)


class EqImportExportTests(unittest.TestCase):
    def test_import_autoeq_easyeffects_and_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)

            # 1. GraphicEQ.txt
            gfx = tdir / "Test_GraphicEQ.txt"
            gfx.write_text(
                "GraphicEQ: 25 -8.0; 63 -6.0; 250 -1.5; 1000 1.5; 4000 2.5; 8000 -1.5; 16000 -5.0\n",
                encoding="utf-8",
            )
            r_gfx = import_eq_file(gfx)
            self.assertTrue(r_gfx.fitted)
            self.assertIsNotNone(r_gfx.wrms_db)
            self.assertLess(r_gfx.wrms_db, 2.0)
            self.assertEqual(len(r_gfx.profiles[0].gains_db), 5)
            self.assertTrue(all(-6.0 <= g <= 6.0 for g in r_gfx.profiles[0].gains_db))

            # 2. ParametricEQ.txt (EqualizerAPO)
            peq = tdir / "Test_ParametricEQ.txt"
            peq.write_text(
                "\n".join(
                    [
                        "Preamp: -4.0 dB",
                        "Filter 1: ON LSC Fc 105 Hz Gain -5.0 dB Q 0.70",
                        "Filter 2: ON PK Fc 250 Hz Gain -1.5 dB Q 1.20",
                        "Filter 3: ON PK Fc 3500 Hz Gain 3.0 dB Q 1.50",
                        "Filter 4: ON HSC Fc 9000 Hz Gain -3.5 dB Q 0.70",
                    ]
                ),
                encoding="utf-8",
            )
            r_peq = import_eq_file(peq)
            self.assertTrue(r_peq.fitted)
            self.assertLess(r_peq.wrms_db, 2.0)

            # 3. FixedBandEQ.txt
            fbeq = tdir / "Test_FixedBandEQ.txt"
            fbeq.write_text(
                "\n".join(
                    [
                        "Preamp: -1.5 dB",
                        "Filter 1: ON PK Fc 62 Hz Gain -3.0 dB Q 1.41",
                        "Filter 2: ON PK Fc 250 Hz Gain -1.0 dB Q 1.41",
                        "Filter 3: ON PK Fc 1000 Hz Gain 1.5 dB Q 1.41",
                        "Filter 4: ON PK Fc 4000 Hz Gain 2.0 dB Q 1.41",
                        "Filter 5: ON PK Fc 8000 Hz Gain -1.0 dB Q 1.41",
                    ]
                ),
                encoding="utf-8",
            )
            r_fbeq = import_eq_file(fbeq)
            self.assertTrue(r_fbeq.fitted)
            self.assertLess(r_fbeq.wrms_db, 2.0)

            # 4. AutoEq CSV
            csvf = tdir / "Test.csv"
            csvf.write_text(
                "frequency,equalization\n25,-7.0\n63,-5.0\n250,-1.0\n1000,1.5\n4000,2.5\n8000,-1.5\n16000,-4.0\n",
                encoding="utf-8",
            )
            r_csv = import_eq_file(csvf)
            self.assertTrue(r_csv.fitted)
            self.assertLess(r_csv.wrms_db, 2.0)

            # 5. EasyEffects JSON
            ee = tdir / "easyeffects.json"
            ee.write_text(
                '{"output": {"equalizer#0": {"band0": {"frequency": 105.0, "gain": -5.0, "q": 0.7, "type": "Low-shelf", "mute": false}, "band1": {"frequency": 3500.0, "gain": 3.0, "q": 1.4, "type": "Bell", "mute": false}}}}',
                encoding="utf-8",
            )
            r_ee = import_eq_file(ee)
            self.assertTrue(r_ee.fitted)
            self.assertLess(r_ee.wrms_db, 2.0)

            # 6. Native JSON export + re-import round-trip (single and multi)
            bundle = tdir / "bundle.json"
            p1 = SoundProfile("Harman 5-Band", (-5.5, -1.0, 2.0, 2.5, -1.5), bass_boost=False)
            p2 = SoundProfile("Warm Desk", (2.0, 1.0, 0.0, -1.0, -1.5), bass_boost=True)
            export_profiles_json(bundle, [p1, p2])
            r_json = import_eq_file(bundle)
            self.assertFalse(r_json.fitted)
            self.assertEqual(len(r_json.profiles), 2)
            self.assertEqual(r_json.profiles[0].name, "Harman 5-Band")
            self.assertEqual(r_json.profiles[1].bass_boost, True)

            # 7. Reject unsupported files
            bad = tdir / "bad.txt"
            bad.write_text("not an eq file", encoding="utf-8")
            with self.assertRaises(ValueError):
                import_eq_file(bad)


class DependencyGuardsTests(unittest.TestCase):
    def test_tray_bass_boost_requires_equalizer_mode(self) -> None:
        st_eq = HeadsetState(sound_mode=SoundMode.EQUALIZER)
        st_pod = HeadsetState(sound_mode=SoundMode.PODCAST)
        st_pers = HeadsetState(sound_mode=SoundMode.PERSONALIZATION)

        def bass_enabled(state: HeadsetState, conn: bool) -> bool:
            spec = dict((item_id, props) for item_id, props in build_menu_spec(state, conn))
            return bool(spec[ID_BASS_BOOST]["enabled"])

        self.assertTrue(bass_enabled(st_eq, True))
        self.assertFalse(bass_enabled(st_eq, False))
        self.assertFalse(bass_enabled(st_pod, True))
        self.assertFalse(bass_enabled(st_pers, True))

    def test_resolve_reset_target_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(Path(tmp) / "profiles.json")
            store.save("Late Night", [1.5, 0.0, -1.0, 0.5, 2.0], bass_boost=True)

            # 1. Already matching a profile -> None (no reset needed)
            self.assertIsNone(resolve_reset_target(store, [0.0, 0.0, 0.0, 0.0, 0.0], False, "Neutral"))
            self.assertIsNone(resolve_reset_target(store, [2.0, 0.5, -0.5, 1.5, 2.5], False, "Rock"))

            # 2. Modified from built-in Rock -> resets to Rock
            t_rock = resolve_reset_target(store, [2.0, 0.5, 0.0, 1.5, 2.5], False, "Rock")
            self.assertIsNotNone(t_rock)
            self.assertEqual(t_rock.name, "Rock")

            # 3. Modified from saved user profile -> resets to that user profile
            t_user = resolve_reset_target(store, [1.5, 0.0, -1.0, 0.5, 1.0], True, "Late Night")
            self.assertIsNotNone(t_user)
            self.assertEqual(t_user.name, "Late Night")

            # 4. Started session on unknown custom curve -> falls back to Neutral
            t_unknown = resolve_reset_target(store, [1.0, 2.0, 0.0, -1.0, 0.5], False, None)
            self.assertIsNotNone(t_unknown)
            self.assertEqual(t_unknown.name, "Neutral")

            # 5. Base user profile deleted mid-session -> falls back to Neutral
            store.delete("Late Night")
            t_deleted = resolve_reset_target(store, [1.5, 0.0, -1.0, 0.5, 1.0], True, "Late Night")
            self.assertIsNotNone(t_deleted)
            self.assertEqual(t_deleted.name, "Neutral")


if __name__ == "__main__":
    unittest.main()
