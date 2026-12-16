"""Unified CLI and desktop GUI entrypoint for Sennheiser ACCENTUM Plus."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

from .config import load_config
from .eq_import import export_profiles_json, import_eq_file
from .profiles import ProfileStore
from .protocol import (
    EQ_DISPLAY_FREQS,
    PERSONALIZATION_LABELS,
    AntiWindMode,
    AudioPromptMode,
    SoundMode,
)
from .transport import connect_sync


def _parse_bool(raw: str) -> bool:
    v = raw.strip().lower()
    if v in ("1", "on", "true", "yes", "enable", "enabled"):
        return True
    if v in ("0", "off", "false", "no", "disable", "disabled"):
        return False
    raise argparse.ArgumentTypeError(f"Expected on/off, got '{raw}'")


def _print_status(state, as_json: bool) -> None:
    if as_json:
        payload = asdict(state)
        payload["anc_strength"] = state.anc_strength
        payload["noise_control_mode"] = state.noise_control_mode
        payload["codec_name"] = state.codec_name
        payload["charging_label"] = state.charging_state.label
        payload["wear_label"] = state.wear_state.label
        print(json.dumps(payload, indent=2))
        return

    bat = f"{state.battery_percent}%" if state.battery_percent is not None else "unknown"
    print(f"Device:       {state.local_name} ({state.model_id or 'ACCENTUM Plus'})")
    print(f"Address:      {state.mac}")
    print(f"Firmware:     {state.firmware or '-'}  |  Serial: {state.serial or '-'}")
    print(f"Battery:      {bat} ({state.charging_state.label})  |  Protection 80%: {'on' if state.battery_protection else 'off'}")
    print(f"Wear state:   {state.wear_state.label}")

    nc_mode = state.noise_control_mode
    lvl = state.transparency_level if nc_mode == "transparency" else state.anc_strength
    print(f"Noise ctrl:   {nc_mode} ({lvl}%)  |  Anti-Wind: {state.anc_anti_wind.label}  |  Pause on TH: {'on' if state.pause_on_transparency else 'off'}")

    eq_str = "  ".join(f"{f}={g:+.1f}" for f, g in zip(EQ_DISPLAY_FREQS, state.eq_gains_db))
    matched = ProfileStore().find_matching(state.eq_gains_db, state.bass_boost)
    profile_tag = matched.name if (matched and state.sound_mode == SoundMode.EQUALIZER) else "Custom"
    print(f"Sound mode:   {state.sound_mode.label}  |  Bass Boost: {'on' if state.bass_boost else 'off'}  |  Profile: {profile_tag}")
    print(f"EQ (dB):      {eq_str}")
    print(
        "Controls:     "
        f"on-head={'on' if state.on_head_detection else 'off'}, "
        f"smart-pause={'on' if state.smart_pause else 'off'}, "
        f"touch={'on' if state.touch_controls else 'off'}, "
        f"auto-answer={'on' if state.auto_answer else 'off'}, "
        f"comfort-call={'on' if state.comfort_call else 'off'}, "
        f"sidetone={state.sidetone}, "
        f"prompts={state.audio_prompt_mode.label}, "
        f"auto-off={state.auto_power_off_seconds // 60}m"
    )
    sr = f" {state.sample_rate_hz / 1000:.1f} kHz" if state.sample_rate_hz else ""
    pers = PERSONALIZATION_LABELS.get(state.personalization_state, str(state.personalization_state))
    print(
        f"Audio link:   {state.codec_name}{sr}  |  High-Res: {'on' if state.high_res_audio else 'off'}  |  Personalization: {pers}"
    )
    if state.paired_devices:
        peers = ", ".join(
            f"[{d.index}] {d.name} ({'connected' if d.connected else 'idle'})"
            for d in state.paired_devices
        )
        print(f"Paired:       {peers}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="accentum-plus", description="Sennheiser ACCENTUM Plus Linux controller")
    p.add_argument("--mac", default="", help="Bluetooth MAC address override")
    sub = p.add_subparsers(dest="cmd")

    gui_p = sub.add_parser("gui", help="Launch desktop window and system tray")
    gui_p.add_argument("--minimized", action="store_true", help="Start hidden in the system tray")

    st_p = sub.add_parser("status", help="Show full headphone status")
    st_p.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    sub.add_parser("battery", help="Show battery percentage and charging state")

    anc_p = sub.add_parser("anc", help="Control ANC / Transparency mode")
    anc_p.add_argument("mode", choices=["anc", "adaptive", "transparency", "off"])
    anc_p.add_argument("--level", type=int, help="ANC or Transparency level (0-100)")
    anc_p.add_argument("--wind", choices=["off", "auto", "max"], help="Anti-wind mode")

    bass_p = sub.add_parser("bass", help="Toggle Bass Boost")
    bass_p.add_argument("value", type=_parse_bool)

    eq_p = sub.add_parser("eq", help="Apply a profile name or 5 band gains (-6.0 to +6.0 dB)")
    eq_p.add_argument("values", nargs="+", help="Profile name or 5 dB floats")

    prof_p = sub.add_parser("profile", help="Manage local Sound Profiles (built-in and user-created)")
    prof_sub = prof_p.add_subparsers(dest="profile_cmd", required=True)
    prof_sub.add_parser("list", help="List built-in and saved user profiles")
    prof_apply = prof_sub.add_parser("apply", help="Apply a Sound Profile to the headphones")
    prof_apply.add_argument("name", help="Profile name")
    prof_save = prof_sub.add_parser("save", help="Save current live headphone EQ + Bass Boost as a user profile")
    prof_save.add_argument("name", help="New or existing user profile name")
    prof_ren = prof_sub.add_parser("rename", help="Rename a user profile")
    prof_ren.add_argument("old_name", help="Existing user profile name")
    prof_ren.add_argument("new_name", help="New user profile name")
    prof_del = prof_sub.add_parser("delete", help="Delete a user profile")
    prof_del.add_argument("name", help="User profile name")
    prof_imp = prof_sub.add_parser(
        "import",
        help="Import ACCENTUM Plus JSON, AutoEq (GraphicEQ/ParametricEQ/FixedBandEQ/CSV), or EasyEffects JSON",
    )
    prof_imp.add_argument("file", help="Path to EQ or profile JSON/TXT/CSV file")
    prof_imp.add_argument("--name", default="", help="Override imported profile name")
    prof_imp.add_argument("--apply", action="store_true", help="Apply imported profile to headphones")
    prof_exp = prof_sub.add_parser("export", help="Export profiles or current live EQ to JSON")
    prof_exp.add_argument("file", help="Output JSON file path")
    exp_grp = prof_exp.add_mutually_exclusive_group()
    exp_grp.add_argument("--name", default="", help="Export a single built-in or user profile")
    exp_grp.add_argument("--current", action="store_true", help="Export current live headphone EQ + Bass Boost")
    exp_grp.add_argument("--all", action="store_true", help="Export all saved user profiles (default)")

    set_p = sub.add_parser("set", help="Set a headphone setting")
    set_p.add_argument(
        "setting",
        choices=[
            "on-head",
            "smart-pause",
            "touch",
            "auto-answer",
            "comfort-call",
            "battery-protection",
            "high-res",
            "transparency-pause",
            "sidetone",
            "auto-off",
            "prompts",
            "sound-mode",
            "name",
        ],
    )
    set_p.add_argument("value", help="Value for the setting")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    # Support bare `--minimized` when invoked as `accentum-plus --minimized` from autostart.
    if argv is None:
        argv = sys.argv[1:]
    if argv == ["--minimized"]:
        argv = ["gui", "--minimized"]

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.cmd in (None, "gui"):
        from .ui import run_gui

        return run_gui(start_minimized=getattr(args, "minimized", False))

    store = ProfileStore()
    if args.cmd == "profile":
        try:
            if args.profile_cmd == "list":
                for p in store.all_profiles():
                    tag = "built-in" if p.builtin else "user"
                    bb = "  +bass" if p.bass_boost else ""
                    vals = " ".join(f"{g:+.1f}" for g in p.gains_db)
                    print(f"{p.name:20s}  [{tag:8s}]  {vals}{bb}")
                return 0
            if args.profile_cmd == "rename":
                renamed = store.rename(args.old_name, args.new_name)
                print(f"Renamed profile to '{renamed.name}'.")
                return 0
            if args.profile_cmd == "delete":
                if store.delete(args.name):
                    print(f"Deleted profile '{args.name}'.")
                    return 0
                print(f"User profile '{args.name}' not found.", file=sys.stderr)
                return 1
            if args.profile_cmd == "import" and not args.apply:
                res = import_eq_file(Path(args.file))
                if len(res.profiles) > 1 and args.name:
                    print("--name can only be used when importing a single profile.", file=sys.stderr)
                    return 2
                for p in res.profiles:
                    target_name = args.name or p.name
                    saved = store.save(target_name, p.gains_db, p.bass_boost)
                    vals = " ".join(f"{g:+.1f}" for g in saved.gains_db)
                    fit_info = f" (fit {res.wrms_db:.2f} dB WRMS)" if res.fitted and res.wrms_db is not None else ""
                    print(f"Imported '{saved.name}' [{res.source_format}]: {vals}{fit_info}")
                return 0
            if args.profile_cmd == "export" and not args.current:
                if args.name:
                    prof = store.find(args.name)
                    if prof is None:
                        print(f"Profile '{args.name}' not found.", file=sys.stderr)
                        return 1
                    export_profiles_json(Path(args.file), [prof])
                    print(f"Exported '{prof.name}' to {args.file}.")
                    return 0
                users = store.user_profiles()
                if not users:
                    print("No saved user profiles to export.", file=sys.stderr)
                    return 1
                export_profiles_json(Path(args.file), users)
                print(f"Exported {len(users)} user profile(s) to {args.file}.")
                return 0
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if args.cmd == "anc":
        if args.level is not None and not (0 <= args.level <= 100):
            print("Level must be between 0 and 100.", file=sys.stderr)
            return 2
        if args.level is not None and args.mode != "anc":
            print("--level is only supported in 'anc' mode.", file=sys.stderr)
            return 2
        if args.wind is not None and args.mode in ("off", "transparency"):
            print("--wind requires 'anc' or 'adaptive' mode.", file=sys.stderr)
            return 2

    cfg = load_config()
    mac = args.mac or cfg.device_mac

    try:
        with connect_sync(preferred_mac=mac) as sess:
            if args.cmd == "status":
                st = sess.read_all(mac=sess.mac)
                _print_status(st, as_json=args.json)
                return 0

            if args.cmd == "battery":
                pct, chg = sess.read_battery_and_charging()
                print(f"{pct}% ({chg.label.lower()})")
                return 0

            if args.cmd == "anc":
                st = sess.read_all(mac=sess.mac)
                sess.set_noise_control_mode(args.mode, st)
                if args.level is not None:
                    if not (0 <= args.level <= 100):
                        print("Level must be between 0 and 100.", file=sys.stderr)
                        return 2
                    if args.mode == "transparency":
                        sess.set_transparency_level(args.level)
                    else:
                        sess.set_anc_level(100 - args.level)
                if args.wind is not None:
                    wind_map = {
                        "off": AntiWindMode.OFF,
                        "max": AntiWindMode.MAX,
                        "auto": AntiWindMode.AUTO,
                    }
                    sess.set_anti_wind(wind_map[args.wind], st)
                print(f"Noise control set to {args.mode}.")
                return 0

            if args.cmd == "bass":
                st = sess.read_all(mac=sess.mac)
                if st.sound_mode != SoundMode.EQUALIZER:
                    print(
                        "Bass Boost is only available in Equalizer mode (run 'set sound-mode eq' first).",
                        file=sys.stderr,
                    )
                    return 1
                sess.set_bass_boost(args.value)
                print(f"Bass Boost {'enabled' if args.value else 'disabled'}.")
                return 0

            if args.cmd == "eq":
                st = sess.read_all(mac=sess.mac)
                if len(args.values) == 1:
                    prof = store.find(args.values[0])
                    if prof is None:
                        names = ", ".join(p.name for p in store.all_profiles())
                        print(f"Unknown profile '{args.values[0]}'. Available: {names}", file=sys.stderr)
                        return 2
                    sess.apply_profile(list(prof.gains_db), prof.bass_boost, st, SoundMode.EQUALIZER)
                    print(f"Applied profile '{prof.name}': " + " ".join(f"{g:+.1f}" for g in prof.gains_db))
                    return 0
                if len(args.values) == 5:
                    gains = [float(x) for x in args.values]
                    sess.set_eq_all(gains, st)
                    print("EQ updated:", " ".join(f"{g:+.1f}" for g in gains))
                    return 0
                print("Pass 1 profile name or 5 band gain floats.", file=sys.stderr)
                return 2

            if args.cmd == "profile":
                if args.profile_cmd == "apply":
                    prof = store.find(args.name)
                    if prof is None:
                        print(f"Profile '{args.name}' not found.", file=sys.stderr)
                        return 1
                    st = sess.read_all(mac=sess.mac)
                    sess.apply_profile(list(prof.gains_db), prof.bass_boost, st, SoundMode.EQUALIZER)
                    print(f"Applied profile '{prof.name}'.")
                    return 0
                if args.profile_cmd == "save":
                    st = sess.read_all(mac=sess.mac)
                    saved = store.save(args.name, st.eq_gains_db, st.bass_boost)
                    print(f"Saved profile '{saved.name}': " + " ".join(f"{g:+.1f}" for g in saved.gains_db))
                    return 0
                if args.profile_cmd == "import":
                    res = import_eq_file(Path(args.file))
                    if len(res.profiles) > 1:
                        print("--apply requires a single profile import.", file=sys.stderr)
                        return 2
                    p = res.profiles[0]
                    saved = store.save(args.name or p.name, p.gains_db, p.bass_boost)
                    st = sess.read_all(mac=sess.mac)
                    sess.apply_profile(list(saved.gains_db), saved.bass_boost, st, SoundMode.EQUALIZER)
                    vals = " ".join(f"{g:+.1f}" for g in saved.gains_db)
                    fit_info = f" (fit {res.wrms_db:.2f} dB WRMS)" if res.fitted and res.wrms_db is not None else ""
                    print(f"Imported and applied '{saved.name}' [{res.source_format}]: {vals}{fit_info}")
                    return 0
                if args.profile_cmd == "export":
                    from .profiles import SoundProfile

                    st = sess.read_all(mac=sess.mac)
                    matched = store.find_matching(st.eq_gains_db, st.bass_boost)
                    prof = SoundProfile(
                        name=matched.name if matched is not None else "ACCENTUM Plus EQ",
                        gains_db=tuple(round(float(g), 1) for g in st.eq_gains_db),
                        bass_boost=bool(st.bass_boost),
                    )
                    export_profiles_json(Path(args.file), [prof])
                    print(f"Exported live EQ '{prof.name}' to {args.file}.")
                    return 0

            if args.cmd == "set":
                k, v = args.setting, args.value
                bool_actions = {
                    "on-head": sess.set_on_head_detection,
                    "smart-pause": sess.set_smart_pause,
                    "touch": sess.set_touch_controls,
                    "auto-answer": sess.set_auto_answer,
                    "comfort-call": sess.set_comfort_call,
                    "battery-protection": sess.set_battery_protection,
                    "high-res": sess.set_high_res_audio,
                    "transparency-pause": sess.set_transparency_pause,
                }
                if k in bool_actions:
                    b = _parse_bool(v)
                    if k == "high-res" and b:
                        st = sess.read_all(mac=sess.mac)
                        if st.sound_mode in (SoundMode.PODCAST, SoundMode.PERSONALIZATION):
                            print(
                                f"Cannot enable High-Res Audio while in {st.sound_mode.label} mode (switch to 'eq' or 'off' first).",
                                file=sys.stderr,
                            )
                            return 1
                    bool_actions[k](b)
                    print(f"{k} set to {'on' if b else 'off'}.")
                    return 0
                if k == "sidetone":
                    lvl = int(v)
                    if not (0 <= lvl <= 5):
                        print("Sidetone must be 0..5.", file=sys.stderr)
                        return 2
                    sess.set_sidetone(lvl)
                    print(f"Sidetone set to {lvl}.")
                    return 0
                if k == "auto-off":
                    mins = int(v)
                    if mins not in (0, 15, 30, 60):
                        print("Auto-off minutes must be 0, 15, 30, or 60.", file=sys.stderr)
                        return 2
                    sess.set_auto_power_off(mins * 60)
                    print(f"Auto power-off set to {mins} min.")
                    return 0
                if k == "prompts":
                    pmap = {
                        "off": AudioPromptMode.OFF,
                        "tones": AudioPromptMode.TONES_ONLY,
                        "voice": AudioPromptMode.TONES_AND_VOICE,
                    }
                    if v.lower() not in pmap:
                        print("Prompts must be off, tones, or voice.", file=sys.stderr)
                        return 2
                    sess.set_prompt_mode(pmap[v.lower()])
                    print(f"Audio prompts set to {v.lower()}.")
                    return 0
                if k == "sound-mode":
                    smap = {
                        "off": SoundMode.OFF,
                        "eq": SoundMode.EQUALIZER,
                        "equalizer": SoundMode.EQUALIZER,
                        "podcast": SoundMode.PODCAST,
                        "personalization": SoundMode.PERSONALIZATION,
                    }
                    if v.lower() not in smap:
                        print("Sound mode must be off, eq, podcast, or personalization.", file=sys.stderr)
                        return 2
                    st = sess.read_all(mac=sess.mac)
                    sess.set_sound_mode(smap[v.lower()], st)
                    print(f"Sound mode set to {v.lower()}.")
                    return 0
                if k == "name":
                    sess.rename_device(v)
                    print(f"Device name set to '{v}'.")
                    return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0
