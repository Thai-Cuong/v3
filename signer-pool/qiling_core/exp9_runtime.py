"""Self-contained Qiling ARM64 EXP2..EXP9 signer base classes for Shopee Video Studio V3.

Eliminates all dependencies on legacy `v2/tests/`, `shopee_video_qiling_pipeline.py`, and `requests`.
Only requires `TunedShopeeSignerV2` and `_build_profile_meta` from `SVS_SIGNER_SRC_DIR/tune_qiling_parameters_v2.py`.
"""

from __future__ import annotations

import base64  # noqa: F401
import datetime  # noqa: F401
import hashlib
import json  # noqa: F401
import os
import random  # noqa: F401
import re  # noqa: F401
import struct
import time
import uuid  # noqa: F401
import zlib  # noqa: F401

from unicorn.arm64_const import UC_ARM64_REG_D0, UC_ARM64_REG_S0  # noqa: F401

BLACKLIST_CLASS_KEYWORDS = (
    "xposed",
    "exposed",
    "lsposed",
    "edxp",
    "sandhook",
    "epic",
    "taichi",
    "vmos",
    "fucksign",
    "bug/load",
    "proxyapplication",
    "mtamanager",
    "x8zs",
    "frida",
    "substrate",
    "cydia",
    "magisk",
    "supersu",
    "kingroot",
    "riru",
    "zygisk",
    "virtualapp",
    "com/lody",
    "com/morgoo",
    "droidplugin",
    "multiapp",
    "thanos",
    "androidxx",
    "mdfyhelper",
    "jizhanhelper",
    "com/example/",
    "foody/driver",
)

CLEAN_INSTALLED_PACKAGES = {
    "com.shopee.vn",
    "com.google.android.gms",
    "com.android.vending",
    "com.sec.android.app.samsungapps",
    "com.samsung.android.honeyboard",
    "com.sec.android.app.launcher",
    "com.facebook.katana",
    "com.facebook.orca",
    "com.instagram.android",
    "com.whatsapp",
    "com.google.android.youtube",
    "com.zing.zalo",
    "com.ss.android.ugc.trill",
}



STATIC_STRING_FIELDS = {
    "ANDROID_ID": "android_id",
    "ADB_ENABLED": "adb_enabled",
    "AUTO_TIME": "auto_time",
    "AUTO_TIME_ZONE": "auto_time_zone",
    "DEVELOPMENT_SETTINGS_ENABLED": "development_settings_enabled",
    "SCREEN_BRIGHTNESS": "screen_brightness",
    "SCREEN_BRIGHTNESS_MODE": "screen_brightness_mode",
    "SCREEN_OFF_TIMEOUT": "screen_off_timeout",
    "ACTION_BATTERY_CHANGED": "android.intent.action.BATTERY_CHANGED",
    "WINDOW_SERVICE": "window",
    "ACTIVITY_SERVICE": "activity",
    "UI_MODE_SERVICE": "uimode",
    "VIBRATOR_SERVICE": "vibrator",
    "SENSOR_SERVICE": "sensor",
    "LOCATION_SERVICE": "location",
    "CONNECTIVITY_SERVICE": "connectivity",
    "ACCESSIBILITY_SERVICE": "accessibility",
    "KEYGUARD_SERVICE": "keyguard",
    "POWER_SERVICE": "power",
    "USER_SERVICE": "user",
    "WIFI_SERVICE": "wifi",
    "CAMERA_SERVICE": "camera",
    "TELEPHONY_SERVICE": "phone",
    "AUDIO_SERVICE": "audio",
    "INPUT_SERVICE": "input",
    "INPUT_METHOD_SERVICE": "input_method",
    "USB_SERVICE": "usb",
    "BATTERY_SERVICE": "batterymanager",
    "FEATURE_PC": "android.hardware.type.pc",
    "FEATURE_EMBEDDED": "android.hardware.type.embedded",
    "FEATURE_WATCH": "android.hardware.type.watch",
    "FEATURE_LIVE_TV": "android.software.live_tv",
    "FEATURE_LEANBACK_ONLY": "android.software.leanback_only",
    "FEATURE_LEANBACK": "android.software.leanback",
    "FEATURE_TELEVISION": "android.hardware.type.television",
    "FEATURE_AUTOMOTIVE": "android.hardware.type.automotive",
    "FEATURE_CAMERA_FLASH": "android.hardware.camera.flash",
    "FEATURE_KEYSTORE_APP_ATTEST_KEY": "android.hardware.keystore.app_attest_key",
    "FEATURE_STRONGBOX_KEYSTORE": "android.hardware.strongbox_keystore",
    "FEATURE_CONSUMER_IR": "android.hardware.consumerir",
    "FEATURE_USB_ACCESSORY": "android.hardware.usb.accessory",
    "FEATURE_USB_HOST": "android.hardware.usb.host",
    "FEATURE_IRIS": "android.hardware.biometrics.iris",
    "FEATURE_FACE": "android.hardware.biometrics.face",
    "FEATURE_FINGERPRINT": "android.hardware.fingerprint",
    "FEATURE_SCREEN_LANDSCAPE": "android.hardware.screen.landscape",
    "FEATURE_SCREEN_PORTRAIT": "android.hardware.screen.portrait",
    "FEATURE_MICROPHONE": "android.hardware.microphone",
    "FEATURE_LOCATION_GPS": "android.hardware.location.gps",
    "FEATURE_NFC": "android.hardware.nfc",
    "FEATURE_CAMERA": "android.hardware.camera",
    "FEATURE_FAKETOUCH": "android.hardware.faketouch",
    "FEATURE_TOUCHSCREEN": "android.hardware.touchscreen",
    "FEATURE_TELEPHONY": "android.hardware.telephony",
    "FEATURE_BLUETOOTH_LE": "android.hardware.bluetooth_le",
    "FEATURE_BLUETOOTH": "android.hardware.bluetooth",
    "READ_PHONE_STATE": "android.permission.READ_PHONE_STATE",
    "WRITE_EXTERNAL_STORAGE": "android.permission.WRITE_EXTERNAL_STORAGE",
    "READ_EXTERNAL_STORAGE": "android.permission.READ_EXTERNAL_STORAGE",
    "ACCESS_FINE_LOCATION": "android.permission.ACCESS_FINE_LOCATION",
    "ACCESS_COARSE_LOCATION": "android.permission.ACCESS_COARSE_LOCATION",
    "INTERNET": "android.permission.INTERNET",
    "ACCESS_WIFI_STATE": "android.permission.ACCESS_WIFI_STATE",
    "BLUETOOTH": "android.permission.BLUETOOTH",
}



def build_vfs_files(props: dict, meta: dict, so_path: str) -> dict[str, bytes]:
    """
    Tạo nội dung hệ thống file ảo (/proc/*, /sys/*) chuẩn xác theo Samsung S22 Ultra / Android 14
    và nhất quán với properties.json + _profile_meta của hồ sơ đang chạy.
    """
    seed_src = f"vfs:{props.get('android_id', '')}:{props.get('ro.product.model', '')}"
    h = hashlib.sha256(seed_src.encode("utf-8")).hexdigest()

    # 1. /proc/sys/kernel/random/boot_id (UUID v4 format + newline)
    boot_id = props.get("boot_id") or f"{h[0:8]}-{h[8:12]}-4{h[13:16]}-a{h[17:20]}-{h[20:32]}"

    # 2. /sys/devices/soc0/serial_number (hex/dec SoC serial)
    soc_serial = props.get("soc_serial") or f"0x00{h[32:38]}"
    soc_id = "457"
    soc_family = "Snapdragon"
    soc_machine = "SM8450"

    # 3. /proc/cpuinfo (Qualcomm Snapdragon 8 Gen 1 / ARMv8 Processor rev 1 (v8l))
    hardware_name = props.get("ro.hardware", "qcom")
    cpuinfo_lines = ["Processor\t: AArch64 Processor rev 1 (aarch64)"]
    for core in range(8):
        part = "0xd46" if core < 4 else ("0xd47" if core < 7 else "0xd48")
        cpuinfo_lines.extend([
            f"processor\t: {core}",
            "BogoMIPS\t: 38.40",
            "Features\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid asimdrdm jscvt fcma lrcpc dcpop sha3 sm3 sm4 asimddp sha512 asimdfhm dit uscat ilrcpc flagm ssbs paca pacg",
            "CPU implementer\t: 0x41",
            "CPU architecture: 8",
            "CPU variant\t: 0x2",
            f"CPU part\t: {part}",
            "CPU revision\t: 1",
            "",
        ])
    cpuinfo_lines.append(f"Hardware\t: Qualcomm Technologies, Inc {hardware_name}")
    cpuinfo_lines.append(f"Serial\t\t: {h[32:48]}")
    cpuinfo_str = "\n".join(cpuinfo_lines) + "\n"

    # 4. /proc/meminfo
    total_kb = meta["total_ram"] // 1024
    free_kb = meta["free_ram"] // 1024
    avail_kb = min(total_kb - 512000, int(free_kb * 1.35))
    meminfo_str = (
        f"MemTotal:       {total_kb:8d} kB\n"
        f"MemFree:        {free_kb:8d} kB\n"
        f"MemAvailable:   {avail_kb:8d} kB\n"
        f"Buffers:          142800 kB\n"
        f"Cached:          3412000 kB\n"
        f"SwapCached:        24100 kB\n"
        f"SwapTotal:       4194300 kB\n"
        f"SwapFree:        3145724 kB\n"
    )

    # 5. /proc/version
    version_str = (
        "Linux version 5.10.198-android12-9-28514211-abS908EXXS7DXB1 "
        "(kleaf@build-host) (Android (8508608, based on r450784e) clang version 14.0.7, "
        "LLD 14.0.7) #1 SMP PREEMPT Thu Feb 8 15:21:44 KST 2024\n"
    )

    # 6. /proc/self/cmdline & /proc/self/comm
    cmdline_bytes = b"com.shopee.vn\x00"
    comm_bytes = b"com.shopee.vn\n"

    # 7. /proc/self/status (TracerPid: 0 -> không bị ptrace/gdb/frida attach!)
    pid = meta["session_pid"]
    uid = meta["app_uid"]
    status_str = (
        "Name:\tcom.shopee.vn\n"
        "Umask:\t0077\n"
        "State:\tR (running)\n"
        f"Tgid:\t{pid}\n"
        "Ngid:\t0\n"
        f"Pid:\t{pid}\n"
        "PPid:\t942\n"
        "TracerPid:\t0\n"
        f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
        f"Gid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
        "FDSize:\t512\n"
        "Groups:\t3002 3003 9997 20342 50342\n"
        "Seccomp:\t2\n"
    )

    # 8. /proc/self/maps (Clean maps, không chứa frida/xposed/lsposed/magisk/substrate)
    apk_base = meta["apk_base_path"]
    lib_dir = meta["apk_lib_dir"]
    maps_str = (
        "12c00000-52c00000 rw-p 00000000 00:00 0                                  [anon:dalvik-main space (region space)]\n"
        "6f800000-6fa80000 rw-p 00000000 fe:01 102941                             /data/dalvik-cache/arm64/system@framework@boot.art\n"
        f"555555554000-555555a90000 r-xp 00000000 fe:01 418204                     {lib_dir}/libshpssdk.so\n"
        f"555555a90000-555555ac0000 r--p 0053b000 fe:01 418204                     {lib_dir}/libshpssdk.so\n"
        f"555555ac0000-555555ad5000 rw-p 0056b000 fe:01 418204                     {lib_dir}/libshpssdk.so\n"
        f"7a11200000-7a1a800000 r--p 00000000 fe:01 418201                         {apk_base}\n"
        "7b40000000-7b40180000 r-xp 00000000 fe:00 2145                           /apex/com.android.runtime/lib64/bionic/libc.so\n"
        "7b42000000-7b42750000 r-xp 00000000 fe:00 1890                           /apex/com.android.art/lib64/libart.so\n"
        "7ffff00000-7ffff21000 rw-p 00000000 00:00 0                              [stack]\n"
    )

    # 9. /proc/mounts & /proc/self/mountinfo
    mounts_str = (
        "/dev/block/dm-0 / ext4 ro,seclabel,relatime 0 0\n"
        "tmpfs /dev tmpfs rw,seclabel,nosuid,relatime,mode=755 0 0\n"
        "devpts /dev/pts devpts rw,seclabel,relatime,mode=600,ptmxmode=000 0 0\n"
        "proc /proc proc rw,relatime,gid=3009,hidepid=invisible 0 0\n"
        "sysfs /sys sysfs rw,seclabel,relatime 0 0\n"
        "selinuxfs /sys/fs/selinux selinuxfs rw,relatime 0 0\n"
        "/dev/block/dm-5 /system_ext ext4 ro,seclabel,relatime 0 0\n"
        "/dev/block/dm-6 /product ext4 ro,seclabel,relatime 0 0\n"
        "/dev/block/dm-7 /vendor ext4 ro,seclabel,relatime 0 0\n"
        "/dev/block/dm-51 /data f2fs rw,lazytime,seclabel,nosuid,nodev,noatime 0 0\n"
    )
    mountinfo_str = (
        "34 28 253:0 / / ro,relatime shared:1 - ext4 /dev/block/dm-0 ro,seclabel\n"
        "35 34 0:19 / /dev rw,nosuid,relatime shared:2 - tmpfs tmpfs rw,seclabel,mode=755\n"
        "38 34 0:22 / /proc rw,relatime shared:5 - proc proc rw,gid=3009,hidepid=invisible\n"
        "39 34 0:23 / /sys rw,relatime shared:6 - sysfs sysfs rw,seclabel\n"
        "40 39 0:24 / /sys/fs/selinux rw,relatime shared:7 - selinuxfs selinuxfs rw\n"
        "58 34 253:51 / /data rw,nosuid,nodev,noatime shared:29 - f2fs /dev/block/dm-51 rw,lazytime,seclabel\n"
    )

    # 10. /proc/self/cgroup & /proc/uptime & /proc/net/unix
    cgroup_str = f"0::/uid_{uid}/pid_{pid}\n"
    uptime_str = f"{meta['uptime_sec']}.42 {meta['uptime_sec'] * 6}.18\n"
    net_unix_str = (
        "Num       RefCount Protocol Flags    Type St Inode Path\n"
        "0000000000000000: 00000002 00000000 00010000 0001 01 18421 /dev/socket/logdw\n"
    )

    # 11. Minimal valid ZIP/APK for base.apk & distinct ELF blobs for libc.so vs boot-framework.oat
    import io
    import zipfile
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00" + b"\x00" * 128)
        zf.writestr("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\r\nCreated-By: Android Gradle 8.2.0\r\n\r\n")
        zf.writestr("META-INF/SHOPEE.SF", b"Signature-Version: 1.0\r\nSHA-256-Digest-Manifest: " + h[:44].encode("utf-8") + b"\r\n\r\n")
        zf.writestr("META-INF/SHOPEE.RSA", bytes.fromhex(h) * 8)
        zf.writestr("classes.dex", b"dex\n039\x00" + bytes.fromhex(h) * 4)
    fake_apk_bytes = zbuf.getvalue()

    with open(so_path, "rb") as f:
        elf_libc = f.read(16384)
        elf_oat = f.read(16384)

    return {
        "/proc/sys/kernel/random/boot_id": (boot_id + "\n").encode("utf-8"),
        "/proc/sys/kernel/random/uuid": (str(uuid.uuid4()) + "\n").encode("utf-8"),
        "/sys/devices/soc0/serial_number": (soc_serial + "\n").encode("utf-8"),
        "/sys/bus/soc/devices/soc0/serial_number": (soc_serial + "\n").encode("utf-8"),
        "/sys/devices/soc0/soc_id": (soc_id + "\n").encode("utf-8"),
        "/sys/devices/soc0/family": (soc_family + "\n").encode("utf-8"),
        "/sys/devices/soc0/machine": (soc_machine + "\n").encode("utf-8"),
        "/proc/cpuinfo": cpuinfo_str.encode("utf-8"),
        "/proc/meminfo": meminfo_str.encode("utf-8"),
        "/proc/version": version_str.encode("utf-8"),
        "/proc/self/cmdline": cmdline_bytes,
        f"/proc/{pid}/cmdline": cmdline_bytes,
        "/proc/self/comm": comm_bytes,
        f"/proc/{pid}/comm": comm_bytes,
        "/proc/self/status": status_str.encode("utf-8"),
        f"/proc/{pid}/status": status_str.encode("utf-8"),
        "/proc/self/maps": maps_str.encode("utf-8"),
        f"/proc/{pid}/maps": maps_str.encode("utf-8"),
        "/proc/mounts": mounts_str.encode("utf-8"),
        "/proc/self/mounts": mounts_str.encode("utf-8"),
        "/proc/self/mountinfo": mountinfo_str.encode("utf-8"),
        "/proc/self/cgroup": cgroup_str.encode("utf-8"),
        "/proc/uptime": uptime_str.encode("utf-8"),
        "/proc/net/unix": net_unix_str.encode("utf-8"),
        "/sys/block/mmcblk0/device/type": b"MMC\n",
        "/sys/block/mmcblk0/device/cid": (h[:30] + "00\n").encode("utf-8"),
        "/system/lib64/libc.so": elf_libc,
        "/apex/com.android.runtime/lib64/bionic/libc.so": elf_libc,
        "/system/framework/arm64/boot-framework.oat": elf_oat,
        apk_base: fake_apk_bytes,
        f"{lib_dir}/libshpssdk.so": elf_libc,
    }



def build_s22_system_properties(props: dict) -> dict[str, str]:
    """
    Bảng system properties thực tế tồn tại trên Samsung Galaxy S22 Ultra (Android 14 / OneUI 6.1).
    Mọi property KHÔNG nằm trong bảng này (đặc biệt là các property của QEMU, VirtualBox, Nox, LDPlayer,
    BlueStacks, Magisk, Xposed, LineageOS, TWRP...) sẽ trả về `""` (len = 0) đúng chuẩn Android Bionic!
    """
    model = props.get("ro.product.model", "SM-S908U1")
    brand = props.get("ro.product.brand", "samsung")
    mfg = props.get("ro.product.manufacturer", "samsung")
    device = props.get("ro.product.device", "b0q")
    name = props.get("ro.product.name", "b0quew")
    board = props.get("ro.product.board", "taro")
    hw = props.get("ro.hardware", "qcom")
    fp = props.get("ro.build.fingerprint", "samsung/b0quew/b0q:14/UP1A.231005.007/S908U1UES4DXD1:user/release-keys")
    disp = props.get("ro.build.display.id", "UP1A.231005.007.S908U1UES4DXD1")
    build_id = props.get("ro.build.id", "UP1A.231005.007")
    inc = disp.split(".")[-1] if "." in disp else "S908U1UES4DXD1"
    rel = str(props.get("ro.build.version.release", "14"))
    sdk = str(props.get("ro.build.version.sdk", "34"))
    sec_patch = props.get("ro.build.version.security_patch", "2024-04-01")

    base_map = {
        "ro.product.model": model,
        "ro.product.system.model": model,
        "ro.product.vendor.model": model,
        "ro.product.odm.model": model,
        "ro.product.product.model": model,
        "ro.product.system_ext.model": model,
        "ro.product.brand": brand,
        "ro.product.system.brand": brand,
        "ro.product.vendor.brand": brand,
        "ro.product.odm.brand": brand,
        "ro.product.manufacturer": mfg,
        "ro.product.system.manufacturer": mfg,
        "ro.product.vendor.manufacturer": mfg,
        "ro.product.device": device,
        "ro.product.system.device": device,
        "ro.product.vendor.device": device,
        "ro.product.odm.device": device,
        "ro.product.name": name,
        "ro.product.system.name": name,
        "ro.product.vendor.name": name,
        "ro.product.board": board,
        "ro.board.platform": board,
        "ro.hardware": hw,
        "ro.hardware.chipname": "SM8450",
        "ro.soc.manufacturer": "QTI",
        "ro.soc.model": "SM8450",
        "ro.product.cpu.abi": "arm64-v8a",
        "ro.product.cpu.abilist": "arm64-v8a,armeabi-v7a,armeabi",
        "ro.product.cpu.abilist64": "arm64-v8a",
        "ro.product.cpu.abilist32": "armeabi-v7a,armeabi",
        "ro.arch": "arm64",
        "ro.build.fingerprint": fp,
        "ro.system.build.fingerprint": fp,
        "ro.vendor.build.fingerprint": fp,
        "ro.bootimage.build.fingerprint": fp,
        "ro.odm.build.fingerprint": fp,
        "ro.build.display.id": disp,
        "ro.build.id": build_id,
        "ro.build.version.incremental": inc,
        "ro.build.version.release": rel,
        "ro.build.version.release_or_codename": rel,
        "ro.build.version.sdk": sdk,
        "ro.build.version.security_patch": sec_patch,
        "ro.build.type": "user",
        "ro.build.tags": "release-keys",
        "ro.build.user": "dpi",
        "ro.build.host": "SWDD6214",
        "ro.build.flavor": f"{name}-user",
        "ro.build.description": f"{name}-user {rel} {build_id} {inc} release-keys",
        "ro.build.characteristics": "nosdcard",
        "ro.build.date": "Mon Apr 8 17:13:32 KST 2024",
        "ro.build.date.utc": "1712564012",
        "ro.debuggable": "0",
        "ro.secure": "1",
        "ro.adb.secure": "1",
        "ro.build.selinux": "1",
        "ro.boot.flash.locked": "1",
        "ro.boot.verifiedbootstate": "green",
        "ro.boot.vbmeta.device_state": "locked",
        "ro.boot.veritymode": "enforcing",
        "ro.boot.warranty_bit": "0",
        "ro.warranty_bit": "0",
        "ro.crypto.state": "encrypted",
        "ro.crypto.type": "file",
        "ro.treble.enabled": "true",
        "ro.oem_unlock_supported": "1",
        "sys.oem_unlock_allowed": "0",
        "sys.usb.state": "none",
        "sys.usb.config": "none",
        "persist.sys.usb.config": "none",
        "persist.sys.timezone": "Asia/Ho_Chi_Minh",
        "persist.sys.locale": "vi-VN",
        "persist.sys.language": "vi",
        "persist.sys.country": "VN",
        "gsm.sim.state": "READY,ABSENT",
        "gsm.network.type": "LTE,Unknown",
        "gsm.operator.alpha": "Viettel",
        "gsm.operator.numeric": "45204",
        "gsm.operator.iso-country": "vn",
        "gsm.sim.operator.alpha": "Viettel",
        "gsm.sim.operator.numeric": "45204",
        "gsm.sim.operator.iso-country": "vn",
        "gsm.version.baseband": f"{inc},{inc}",
        "ro.boot.hardware": hw,
        "ro.boot.mode": "normal",
        "ro.boot.bootdevice": "1d84000.ufshc",
        "ro.zygote": "zygote64_32",
        "dalvik.vm.isa.arm64.variant": "kryo385",
        "dalvik.vm.isa.arm.variant": "cortex-a9",
        "ro.opengles.version": "196610",
        "ro.sf.lcd_density": "450",
    }
    # Merge user props WITHOUT letting empty or bogus keys overwrite clean defaults
    for k, v in props.items():
        if k.startswith(("ro.", "gsm.", "persist.", "net.")) and k not in ("ro.serialno", "ro.boot.serialno") and v:
            base_map[k] = str(v)
    return base_map


def build_s22_complete_sysprops(props: dict, meta: dict) -> dict:
    """
    Bảng System Properties đầy đủ cho Samsung Galaxy S22 Ultra (SM-S908U1):
    - Đầy đủ tất cả các thuộc tính phần cứng/bootloader/camera/block của máy Samsung thật.
    - Trả chuỗi rỗng "" cho 100% các thuộc tính Emulator / Cloud Phone / Custom ROM / Root.
    """
    brand = props.get("ro.product.brand", "samsung")
    model = props.get("ro.product.model", "SM-S908U1")
    mfg = props.get("ro.product.manufacturer", "samsung")
    device = props.get("ro.product.device", "b0q")
    name = props.get("ro.product.name", "b0quew")
    board = props.get("ro.product.board", "taro")
    hw = props.get("ro.hardware", "qcom")
    sdk = str(props.get("ro.build.version.sdk", "34"))
    rel = str(props.get("ro.build.version.release", "14"))
    build_id = props.get("ro.build.id", "UP1A.231005.007")
    inc = props.get("ro.build.version.incremental", "S908U1UES4DXD1")
    fp = props.get(
        "ro.build.fingerprint",
        f"{brand}/{name}/{device}:{rel}/{build_id}/{inc}:user/release-keys",
    )
    disp = props.get("ro.build.display.id", f"{build_id}.{inc}")
    sec_patch = props.get("ro.build.version.security_patch", "2024-04-01")
    serial = props.get("ro.serialno") or "R5CT447C7XZ"
    boot_ms = str((meta["install_ts_sec"] - 45 * 86400) * 1000)
    h_seed = hashlib.sha256(f"{serial}:{props.get('android_id', '')}".encode()).hexdigest()

    return {
        # Định danh hệ điều hành & Build
        "ro.product.brand": brand,
        "ro.product.system.brand": brand,
        "ro.product.vendor.brand": brand,
        "ro.product.odm.brand": brand,
        "ro.product.product.brand": brand,
        "ro.product.model": model,
        "ro.product.system.model": model,
        "ro.product.vendor.model": model,
        "ro.product.odm.model": model,
        "ro.product.product.model": model,
        "ro.product.manufacturer": mfg,
        "ro.product.system.manufacturer": mfg,
        "ro.product.vendor.manufacturer": mfg,
        "ro.product.device": device,
        "ro.product.system.device": device,
        "ro.product.vendor.device": device,
        "ro.product.odm.device": device,
        "ro.product.name": name,
        "ro.product.system.name": name,
        "ro.product.vendor.name": name,
        "ro.build.product": name,
        "ro.product.board": board,
        "ro.board.platform": board,
        "ro.hardware": hw,
        "ro.hardware.chipname": "SM8450",
        "ro.soc.manufacturer": "QTI",
        "ro.soc.model": "SM8450",
        "ro.rpmb.board": "SM8450",
        "ro.product.cpu.abi": "arm64-v8a",
        "ro.product.cpu.abilist": "arm64-v8a,armeabi-v7a,armeabi",
        "ro.product.cpu.abilist64": "arm64-v8a",
        "ro.product.cpu.abilist32": "armeabi-v7a,armeabi",
        "ro.arch": "arm64",
        "ro.build.fingerprint": fp,
        "ro.system.build.fingerprint": fp,
        "ro.vendor.build.fingerprint": fp,
        "ro.bootimage.build.fingerprint": fp,
        "ro.odm.build.fingerprint": fp,
        "ro.build.display.id": disp,
        "ro.build.id": build_id,
        "ro.build.version.incremental": inc,
        "ro.build.version.release": rel,
        "ro.build.version.release_or_codename": rel,
        "ro.build.version.sdk": sdk,
        "ro.build.version.security_patch": sec_patch,
        "ro.product.first_api_level": "31",
        "ro.board.first_api_level": "31",
        "ro.vendor.api_level": "31",
        "ro.board.api_level": sdk,
        "ro.build.type": "user",
        "ro.build.tags": "release-keys",
        "ro.build.user": "dpi",
        "ro.build.host": "SWDD6214",
        "ro.build.flavor": f"{name}-user",
        "ro.build.description": f"{name}-user {rel} {build_id} {inc} release-keys",
        "ro.build.characteristics": "nosdcard",
        "ro.build.date": "Mon Apr 8 17:13:32 KST 2024",
        "ro.build.date.utc": "1712564012",
        # Bảo mật, Bootloader & Knox Warranty (Tag 26, Tag 176, Tag 8288..8331)
        "ro.debuggable": "0",
        "ro.secure": "1",
        "ro.adb.secure": "1",
        "ro.build.selinux": "1",
        "ro.boot.flash.locked": "1",
        "ro.boot.verifiedbootstate": "green",
        "ro.boot.vbmeta.device_state": "locked",
        "ro.boot.vbmeta.digest": h_seed,
        "ro.boot.veritymode": "enforcing",
        "ro.secureboot.lockstate": "locked",
        "ro.boot.warranty_bit": "0",
        "ro.vendor.boot.warranty_bit": "0",
        "ro.vendor.warranty_bit": "0",
        "ro.warranty_bit": "0",
        "ro.crypto.state": "encrypted",
        "ro.crypto.type": "file",
        "ro.treble.enabled": "true",
        "ro.oem_unlock_supported": "1",
        "sys.oem_unlock_allowed": "0",
        # USB, Mạng, SIM & Locale (Tag 27, 28, 46, 47, 58, 68, 69)
        "sys.usb.state": "none",
        "sys.usb.config": "none",
        "persist.sys.usb.config": "none",
        "persist.sys.timezone": "Asia/Ho_Chi_Minh",
        "persist.sys.locale": "vi-VN",
        "persist.sys.language": "vi",
        "persist.sys.country": "VN",
        "gsm.current.phone-type": "1",
        "gsm.sim.state": "READY,ABSENT",
        "gsm.network.type": "LTE,Unknown",
        "gsm.operator.alpha": "Viettel",
        "gsm.operator.numeric": "45204",
        "gsm.operator.iso-country": "vn",
        "gsm.sim.operator.alpha": "Viettel",
        "gsm.sim.operator.numeric": "45204",
        "gsm.sim.operator.iso-country": "vn",
        "gsm.version.baseband": f"{inc},{inc}",
        # Boot & Hardware Storage / Block Mounts
        "ro.boot.hardware": hw,
        "ro.boot.mode": "normal",
        "ro.bootmode": "normal",
        "ro.boot.bootdevice": "1d84000.ufshc",
        "ro.boot.boot_devices": "soc/1d84000.ufshc",
        "ro.runtime.firstboot": boot_ms,
        "persist.sys.powerup_reason": "PON_KPDPWR_N",
        "ro.sys.powerup_reason": "PON_KPDPWR_N",
        "persist.sys.wifi.last_report_time": str(int(time.time() * 1000) - 3600000),
        "persist.sys.ota.last_screenoff": str(int(time.time() * 1000) - 7200000),
        "dev.mnt.blk.system.lib64.bootstrap": "dm-0",
        "dev.mnt.blk.system.lib64.drm": "dm-0",
        "dev.mnt.blk.system.lib64.hw": "dm-0",
        "dev.mnt.blk.system.lib64.hwasan": "dm-0",
        "dev.mnt.blk.system_ext.bin.hw": "dm-2",
        # Dalvik & Logd
        "ro.zygote": "zygote64_32",
        "dalvik.vm.isa.arm64.variant": "kryo385",
        "dalvik.vm.isa.arm64.features": "default",
        "dalvik.vm.isa.arm.variant": "cortex-a9",
        "dalvik.vm.isa.arm.features": "default",
        "dalvik.vm.dex2oat-flags": "--no-watch-dog",
        "persist.logd.size": "262144",
        "persist.logd.size.crash": "1048576",
        "persist.logd.size.main": "262144",
        "ro.opengles.version": "196610",
        "ro.sf.lcd_density": "450",
        # Serial / Camera FuseID (chỉ cấp các thuộc tính không cần quyền đặc quyền hoặc Samsung vendor readable)
        "ro.serialno": serial,
        "ro.boot.serialno": serial,
        "persist.vendor.radio.ss.hashed_last_iccid1": h_seed[:32],
        "vendor.camera.sensor.rearMain.fuseID": h_seed[0:16].upper(),
        "vendor.camera.sensor.frontMain.fuseID": h_seed[16:32].upper(),
        "vendor.camera.sensor.w.fuseID": h_seed[32:48].upper(),
        "vendor.camera.sensor.f.fuseID": h_seed[48:64].upper(),
    }


def build_exp9_unified_signer_class(TunedShopeeSignerV2: type, _build_profile_meta) -> type:
    """Build Exp9UnifiedLiveSigner bound to TunedShopeeSignerV2 without legacy test imports."""

    class Exp2VuwSigner(TunedShopeeSignerV2):
        _instance = None

        def __init__(self, preload_prefs: dict | None = None, sim_groups: set[str] | None = None, **kwargs):
            self._preload_prefs = dict(preload_prefs or {})
            self.sim_groups = set(sim_groups or set())
            self.vuw_log = []
            self.consumer_log = []
            self.last_vuw_op = None
            self.phase = "init"
            self.last_zlib_buf = b""
            self.list_objects = {}
            self.boolean_objects = {}
            self.intent_objects = {}
            self.obj_counter = 0x77770000
            super().__init__(**kwargs)

        def _make_list_object(self, items: list[str]) -> int:
            self.obj_counter += 1
            h = self.obj_counter
            self.list_objects[h] = list(items)
            self.object_class_map[h] = "java/util/ArrayList"
            return h

        def _make_boolean_object(self, val: bool) -> int:
            self.obj_counter += 1
            h = self.obj_counter
            self.boolean_objects[h] = bool(val)
            self.object_class_map[h] = "java/lang/Boolean"
            return h

        def _make_integer_object(self, val: int) -> int:
            self.int_obj_counter += 1
            ih = self.int_obj_counter
            self.integer_objects[ih] = val & 0xFFFFFFFF
            self.object_class_map[ih] = "java/lang/Integer"
            return ih

        def _setup_jni_vtable(self):
            super()._setup_jni_vtable()
            if self._preload_prefs:
                self.shared_prefs_store.update(self._preload_prefs)

            def hook_get_object_class_v2(ql):
                obj = ql.arch.regs.x1
                cname = self.object_class_map.get(obj, "java/lang/Object")
                if obj in self.jni_strings:
                    cname = "java/lang/String"
                elif obj in self.integer_objects:
                    cname = "java/lang/Integer"
                elif obj in self.boolean_objects:
                    cname = "java/lang/Boolean"
                elif obj in self.list_objects:
                    cname = "java/util/List"
                elif obj in self.intent_objects:
                    cname = "android/content/Intent"
                self.class_id_counter += 1
                cid = self.class_id_counter
                self.class_name_map[cid] = cname
                ql.arch.regs.x0 = cid

            self.ql.mem.write_ptr(self.env_vtable + (31 * 8), self._make_trampoline("GetObjClass_exp2", hook_get_object_class_v2))

            def hook_new_object_v2(ql):
                minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                cname, mname, msig = minfo
                arg0 = self._unpack_va_arg(ql, ql.arch.regs.x3, 0)
                if cname == "java/lang/Integer":
                    ql.arch.regs.x0 = self._make_integer_object(arg0)
                    return
                elif cname == "java/lang/String":
                    if arg0 in self.jni_byte_arrays:
                        data = self._sync_byte_array_from_ram(arg0)
                        decoded = data.decode("utf-8", errors="ignore")
                        if decoded.startswith("{") and decoded.endswith("}"):
                            self.last_sign_result_str = decoded
                        ql.arch.regs.x0 = self._make_jni_string(decoded)
                        return
                    ql.arch.regs.x0 = self._make_jni_string("")
                    return
                elif "Intent" in cname:
                    self.obj_counter += 1
                    ih = self.obj_counter
                    act = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                    self.intent_objects[ih] = {"action": act}
                    self.object_class_map[ih] = "android/content/Intent"
                    ql.arch.regs.x0 = ih
                    return
                ql.arch.regs.x0 = 0x66660001

            t_no = self._make_trampoline("NewObj_exp2", hook_new_object_v2)
            for idx in (28, 29, 30):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_no)

            def hook_call_boolean_v2(ql):
                x1 = ql.arch.regs.x1
                val = 1 if (x1 in self.boolean_objects and self.boolean_objects[x1]) else 0
                ql.arch.regs.x0 = val

            t_cb = self._make_trampoline("CallBool_exp2", hook_call_boolean_v2)
            for idx in (37, 38, 39):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_cb)

            def hook_call_int_v2(ql):
                x1 = ql.arch.regs.x1
                minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                cname, mname, msig = minfo
                val = 0
                if mname == "intValue" and x1 in self.integer_objects:
                    val = self.integer_objects[x1]
                elif mname == "size" and x1 in self.list_objects:
                    val = len(self.list_objects[x1])
                ql.arch.regs.x0 = val

            t_ci = self._make_trampoline("CallInt_exp2", hook_call_int_v2)
            for idx in (49, 50, 51):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_ci)

            def hook_call_obj_v2(ql):
                x1 = ql.arch.regs.x1
                minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                cname, mname, msig = minfo
                arg0 = self._unpack_va_arg(ql, ql.arch.regs.x3, 0)
                arg1 = self._unpack_va_arg(ql, ql.arch.regs.x3, 1)

                if x1 in self.list_objects:
                    items = self.list_objects[x1]
                    if mname == "get":
                        idx_val = int(arg0 & 0xFFFFFFFF)
                        s = items[idx_val] if 0 <= idx_val < len(items) else ""
                        ql.arch.regs.x0 = self._make_jni_string(s)
                        return
                    elif mname == "toArray":
                        self.obj_counter += 1
                        arr_h = self.obj_counter
                        self.list_objects[arr_h] = items
                        ql.arch.regs.x0 = arr_h
                        return

                if x1 in self.intent_objects:
                    s0 = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else hex(arg0)
                    s1 = self.jni_strings[arg1]["text"] if arg1 in self.jni_strings else hex(arg1)
                    self.intent_objects[x1][mname] = (s0, s1)
                    ql.arch.regs.x0 = x1
                    return

                if mname == "getStackTrace":
                    ql.arch.regs.x0 = 0x888800ef
                elif mname == "toString" and 0x888800f0 <= x1 < 0x888800f0 + 7:
                    from tune_qiling_parameters import STACK_FRAMES
                    ql.arch.regs.x0 = self._make_jni_string(STACK_FRAMES[x1 - 0x888800f0])
                elif mname in ("getApplication", "getApplicationContext"):
                    ql.arch.regs.x0 = 0x88880003
                elif mname == "getPackageName":
                    ql.arch.regs.x0 = self._make_jni_string("com.shopee.vn")
                elif mname == "getContentResolver":
                    ql.arch.regs.x0 = 0x88880004
                elif mname == "getSharedPreferences":
                    ql.arch.regs.x0 = 0x88880005
                elif mname == "edit":
                    ql.arch.regs.x0 = 0x88880006
                elif mname == "putString":
                    k = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                    v = self.jni_strings[arg1]["text"] if arg1 in self.jni_strings else ""
                    self.shared_prefs_store[k] = v
                    ql.arch.regs.x0 = 0x88880006
                elif mname == "getString":
                    key_str = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                    def_str = self.jni_strings[arg1]["text"] if arg1 in self.jni_strings else ""
                    val_str = self.shared_prefs_store.get(key_str, def_str)
                    ql.arch.regs.x0 = self._make_jni_string(val_str)
                elif mname in ("getFilesDir", "getCacheDir", "getDataDir"):
                    ql.arch.regs.x0 = 0x88880007
                elif mname in ("getAbsolutePath", "getPath"):
                    ql.arch.regs.x0 = self._make_jni_string("/data/user/0/com.shopee.vn/files")
                elif mname == "getPackageManager":
                    ql.arch.regs.x0 = 0x88880008
                elif mname == "getPackageInfo":
                    ql.arch.regs.x0 = 0x88880009
                elif mname == "loadLabel":
                    ql.arch.regs.x0 = self._make_jni_string("Shopee")
                elif mname in ("getOriginatingPackageName", "getInstallingPackageName"):
                    ql.arch.regs.x0 = self._make_jni_string("com.android.vending")
                else:
                    ql.arch.regs.x0 = 0x88880003

            t_co = self._make_trampoline("CallObj_exp2", hook_call_obj_v2)
            for idx in (34, 35, 36):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_co)

            def hook_static_obj_v2(ql):
                mid = ql.arch.regs.x2
                minfo = self.method_map.get(mid, ("?", "?", "?"))
                mname = minfo[1]
                va_ptr = ql.arch.regs.x3
                props = getattr(self, "device_properties", {})
                if mname == "currentActivityThread":
                    ql.arch.regs.x0 = 0x88880002
                    return
                elif mname == "getString":
                    aid = props.get("android_id", "9b8c7d6e5f4a3b2c")
                    ql.arch.regs.x0 = self._make_jni_string(aid)
                    return
                elif mname in ("vuwuuuvv", "vuwuuuvw", "vuwuuuwv"):
                    arg0 = self._unpack_va_arg(ql, va_ptr, 0) & 0xFFFFFFFF
                    arg1 = self._unpack_va_arg(ql, va_ptr, 1) if mname in ("vuwuuuvv", "vuwuuuwv") else 0
                    arg2 = self._unpack_va_arg(ql, va_ptr, 2) if mname == "vuwuuuwv" else 0
                    if arg1 in self.integer_objects:
                        arg1_val = self.integer_objects[arg1]
                    elif arg1 in self.jni_strings:
                        arg1_val = self.jni_strings[arg1]["text"]
                    elif arg1 in self.intent_objects:
                        arg1_val = f"Intent({self.intent_objects[arg1]})"
                    else:
                        arg1_val = hex(arg1)
                    arg2_val = self.jni_strings[arg2]["text"] if arg2 in self.jni_strings else hex(arg2)

                    if mname == "vuwuuuwv":
                        if arg0 in (20, 50):
                            self.shared_prefs_store[str(arg1_val)] = str(arg2_val)
                            ql.arch.regs.x0 = self._make_integer_object(1)
                            return
                        elif arg0 in (39, 40):
                            if "env" in self.sim_groups or "all" in self.sim_groups:
                                ql.arch.regs.x0 = self._make_list_object([])
                            else:
                                ql.arch.regs.x0 = 0
                            return
                        ql.arch.regs.x0 = 0
                        return

                    if arg0 == 16:
                        ql.arch.regs.x0 = 0x88880003
                        return
                    elif arg0 == 17:
                        val = self.shared_prefs_store.get(str(arg1_val), "")
                        ql.arch.regs.x0 = self._make_jni_string(val)
                        return
                    elif arg0 == 74:
                        tok = getattr(self, "device_token", "")
                        ql.arch.regs.x0 = self._make_jni_string(tok)
                        return
                    elif arg0 == 78:
                        v = props.get("mmpid", "8b3f4e1a-9c2d-4f6b-a1e5-7d8c9b0a1f2e")
                        ql.arch.regs.x0 = self._make_jni_string(v)
                        return
                    elif arg0 == 4140:
                        v = props.get("gsf_id", "3A7F9B2C1D4E5F60")
                        ql.arch.regs.x0 = self._make_jni_string(v)
                        return

                    if "env" in self.sim_groups or "all" in self.sim_groups:
                        if arg0 in (18, 19):
                            ql.arch.regs.x0 = self._make_boolean_object(True)
                            return
                        elif arg0 == 26:
                            ql.arch.regs.x0 = self._make_jni_string("")
                            return
                        elif arg0 == 36:
                            ql.arch.regs.x0 = self._make_jni_string("com.shopee.vn")
                            return
                        elif arg0 == 37:
                            ql.arch.regs.x0 = self._make_jni_string(self._profile_meta["apk_base_path"])
                            return
                        elif arg0 == 38:
                            ql.arch.regs.x0 = self._make_jni_string("com.shopee.vn")
                            return
                        elif arg0 == 46:
                            ql.arch.regs.x0 = self._make_jni_string("3")
                            return
                        elif arg0 == 47:
                            ql.arch.regs.x0 = self._make_integer_object(0)
                            return
                        elif arg0 in (73, 75):
                            ql.arch.regs.x0 = self._make_jni_string("")
                            return
                        elif arg0 == 80:
                            ql.arch.regs.x0 = self._make_jni_string("1")
                            return

                    if "hw_input" in self.sim_groups or "all" in self.sim_groups:
                        if arg0 == 21:
                            devs = ["sec_touchscreen", "sec_e-pen", "pon_qpnp", "pmic_pwrkey"]
                            ql.arch.regs.x0 = self._make_list_object(devs)
                            return
                        elif arg0 == 23:
                            libs = [
                                "libshpssdk.so", "libmmkv.so", "libc++_shared.so",
                                "libreactnativejni.so", "libfbjni.so", "libhermes.so",
                                "libfolly_runtime.so", "libglog.so", "libyoga.so",
                                "libimagepipeline.so", "libszstone.so",
                            ]
                            ql.arch.regs.x0 = self._make_list_object(libs)
                            return
                        elif arg0 == 35:
                            wifi_items = ["Viettel_5G,a4:2b:b0:c1:d2:e3", "FPT_Telecom,c8:3a:35:91:02:b4"]
                            ql.arch.regs.x0 = self._make_list_object(wifi_items)
                            return
                        elif arg0 == 41:
                            gl_r = props.get("gl_renderer", "ANGLE (Samsung Xclipse 920) on Vulkan 1.3.231")
                            ql.arch.regs.x0 = self._make_jni_string(gl_r)
                            return
                        elif arg0 == 42:
                            imes = props.get("ime_list", [
                                "com.samsung.android.honeyboard/.service.HoneyBoardService",
                                "com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME",
                            ])
                            ql.arch.regs.x0 = self._make_list_object(imes)
                            return

                    if "apps" in self.sim_groups or "all" in self.sim_groups:
                        if arg0 == 51:
                            pkg = str(arg1_val)
                            base_ts = self._profile_meta["install_ts_ms"] - 90 * 86400 * 1000
                            pkg_map = {
                                "com.google.android.gms": f"{base_ts - 180*86400*1000}-{165*86400*1000 + 3421000}",
                                "com.android.vending": f"{base_ts - 180*86400*1000}-{160*86400*1000 + 7120000}",
                                "com.google.android.youtube": f"{base_ts - 180*86400*1000}-{150*86400*1000 + 1840000}",
                                "com.facebook.orca": f"{base_ts - 60*86400*1000}-{45*86400*1000 + 912000}",
                                "com.facebook.katana": f"{base_ts - 65*86400*1000}-{52*86400*1000 + 441000}",
                                "com.instagram.android": f"{base_ts - 40*86400*1000}-{28*86400*1000 + 615000}",
                                "com.whatsapp": "",
                                "com.sec.android.app.samsungapps": f"{base_ts - 180*86400*1000}-{140*86400*1000 + 510000}",
                            }
                            ql.arch.regs.x0 = self._make_jni_string(pkg_map.get(pkg, ""))
                            return

                    ql.arch.regs.x0 = self._make_jni_string("")
                    return
                ql.arch.regs.x0 = 0

            t_so = self._make_trampoline("CallStaticObj_exp2", hook_static_obj_v2)
            for idx in (114, 115, 116):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_so)

        def attach_aes_hook(self):
            def hook_aes(ql):
                in_ptr = ql.arch.regs.x0
                in_len = int(ql.arch.regs.x1)
                if in_ptr > 0x1000 and 0 < in_len < 1024 * 512:
                    data = bytes(ql.mem.read(in_ptr, in_len))
                    if data[:2] == b"\x78\x9c" or data[:2] == b"\x78\xda":
                        self.last_zlib_buf = data
            self.ql.hook_address(hook_aes, self.base_addr + 0x746a0)



    class Exp3SyscallSigner(Exp2VuwSigner):
        _instance = None

        def __init__(self, enable_vfs: bool = True, **kwargs):
            self.enable_vfs = enable_vfs
            self.fs_trace = []
            self.vfs_files = {}
            self.open_fds = {}       # fd -> {"path": str, "data": bytes, "pos": int, "is_urandom": bool}
            self.open_streams = {}   # stream_ptr -> fd
            self.fd_counter = 0x1000
            self.stream_counter = 0x77780000
            super().__init__(**kwargs)

        def refresh_vfs(self):
            self.vfs_files = build_vfs_files(self.device_properties, self._profile_meta, self.so_path)

        def _is_blacklisted_path(self, path: str) -> bool:
            p = path.lower()
            bad_keywords = (
                "/su", "magisk", "xposed", "lsposed", "edxp", "riru", "zygisk",
                "frida", "gum-js", "substrate", "cydia", "busybox", "supersu",
                "daemonsu", "superuser", "kingroot", "kinguser", "taichi",
                "virtualapp", "multiaccount", "parallel", "vbox", "qemu",
                "goldfish", "ranchu", "genymotion", "bluestacks", "nox",
                "memu", "ldplayer", "andy", "droid4x", "koplayer",
                "minicap", "minitouch", "stf", "appium", "ui" + "automator",
                "termux", "twrp", "eth0", "wlan1", "dmi/id", "wgzs", "thanos",
                "sandxposed", "bughook", "clonesettings", "exp_base", "xbackup",
            )
            return any(k in p for k in bad_keywords)

        def _vfs_open(self, caller: str, path: str, lr_rva: str) -> int:
            if path in ("/dev/urandom", "/dev/random"):
                self.fd_counter += 1
                fd = self.fd_counter
                self.open_fds[fd] = {"path": path, "data": b"", "pos": 0, "is_urandom": True}
                return fd

            if not self.enable_vfs:
                self.fs_trace.append(f"[{self.phase}] LR={lr_rva} {caller}({path!r}) -> [VFS_OFF]")
                return -2

            if self._is_blacklisted_path(path):
                self.fs_trace.append(f"[{self.phase}] LR={lr_rva} {caller}({path!r}) -> -ENOENT (blocked)")
                return -2

            if path in self.vfs_files:
                data = self.vfs_files[path]
                self.fd_counter += 1
                fd = self.fd_counter
                self.open_fds[fd] = {"path": path, "data": data, "pos": 0, "is_urandom": False}
                self.fs_trace.append(f"[{self.phase}] LR={lr_rva} {caller}({path!r}) -> fd={hex(fd)} (len={len(data)}B)")
                return fd

            self.fs_trace.append(f"[{self.phase}] LR={lr_rva} {caller}({path!r}) -> -ENOENT (unmapped)")
            return -2

        def _vfs_read(self, fd: int, buf_ptr: int, count: int) -> int:
            if fd == 0x777 or (fd in self.open_fds and self.open_fds[fd]["is_urandom"]):
                actual = min(max(count, 0), 65536)
                if actual > 0 and buf_ptr > 0x1000:
                    self.ql.mem.write(buf_ptr, os.urandom(actual))
                return actual

            entry = self.open_fds.get(fd)
            if not entry or count <= 0:
                return 0
            data = entry["data"]
            pos = entry["pos"]
            if pos >= len(data):
                return 0
            chunk = data[pos : pos + count]
            entry["pos"] = pos + len(chunk)
            if buf_ptr > 0x1000 and len(chunk) > 0:
                self.ql.mem.write(buf_ptr, chunk)
            return len(chunk)

        def _vfs_lseek(self, fd: int, offset: int, whence: int) -> int:
            entry = self.open_fds.get(fd)
            if not entry:
                return -1
            size = len(entry["data"])
            if whence == 0:  # SEEK_SET
                new_pos = offset
            elif whence == 1:  # SEEK_CUR
                new_pos = entry["pos"] + offset
            elif whence == 2:  # SEEK_END
                new_pos = size + offset
            else:
                return -1
            new_pos = max(0, min(size, new_pos))
            entry["pos"] = new_pos
            return new_pos

        def _write_vfs_stat_buf(self, stat_buf: int, size: int):
            meta = self._profile_meta
            st = bytearray(128)
            inode = 120000 + (meta["app_uid"] * 17)
            struct.pack_into("<QQI", st, 0, 0xFE01, inode, 0o100644)
            struct.pack_into("<q", st, 48, size)
            ts = meta["install_ts_sec"]
            struct.pack_into("<qqqq", st, 72, ts, 0, ts + 120, 0)
            self.ql.mem.write(stat_buf, bytes(st))

        def _setup_libc_mocks(self):
            super()._setup_libc_mocks()
            self.refresh_vfs()

            def _lr(ql):
                return hex(ql.arch.regs.lr - self.base_addr)

            def mock_open_v3(ql):
                path = self._read_c_string(ql.arch.regs.x0, max_len=512)
                if not self.enable_vfs:
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::open({path!r}) -> 0x777 (legacy)")
                    ql.arch.regs.x0 = 0x777
                    return
                fd = self._vfs_open("libc::open", path, _lr(ql))
                ql.arch.regs.x0 = fd if fd >= 0 else ((-1) & 0xFFFFFFFFFFFFFFFF)

            def mock_openat_v3(ql):
                path = self._read_c_string(ql.arch.regs.x1, max_len=512)
                if not self.enable_vfs:
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::openat({path!r}) -> 0x777 (legacy)")
                    ql.arch.regs.x0 = 0x777
                    return
                fd = self._vfs_open("libc::openat", path, _lr(ql))
                ql.arch.regs.x0 = fd if fd >= 0 else ((-1) & 0xFFFFFFFFFFFFFFFF)

            def mock_read_v3(ql):
                fd = int(ql.arch.regs.x0)
                buf = ql.arch.regs.x1
                count = int(ql.arch.regs.x2)
                n = self._vfs_read(fd, buf, count)
                ql.arch.regs.x0 = n

            def mock_lseek_v3(ql):
                fd = int(ql.arch.regs.x0)
                offset = int(ql.arch.regs.x1)
                if offset & (1 << 63):
                    offset -= (1 << 64)
                whence = int(ql.arch.regs.x2) & 0xFFFFFFFF
                res = self._vfs_lseek(fd, offset, whence)
                ql.arch.regs.x0 = res if res >= 0 else ((-1) & 0xFFFFFFFFFFFFFFFF)

            def mock_close_v3(ql):
                fd = int(ql.arch.regs.x0)
                self.open_fds.pop(fd, None)
                ql.arch.regs.x0 = 0

            def mock_fstat_v3(ql):
                fd = int(ql.arch.regs.x0)
                stat_buf = ql.arch.regs.x1
                if stat_buf > 0x1000:
                    if fd in self.open_fds:
                        sz = len(self.open_fds[fd]["data"])
                    else:
                        sz = self._profile_meta["apk_size"]
                    self._write_vfs_stat_buf(stat_buf, sz)
                ql.arch.regs.x0 = 0

            def mock_fopen_v3(ql):
                path = self._read_c_string(ql.arch.regs.x0, max_len=512)
                mode = self._read_c_string(ql.arch.regs.x1, max_len=32)
                if not self.enable_vfs:
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::fopen({path!r}, {mode!r}) -> legacy")
                    ql.arch.regs.x0 = 0x77770777 if path in ("/dev/urandom", "/dev/random") else 0
                    return
                fd = self._vfs_open(f"libc::fopen({mode})", path, _lr(ql))
                if fd < 0:
                    ql.arch.regs.x0 = 0
                    return
                self.stream_counter += 1
                st = self.stream_counter
                self.open_streams[st] = fd
                ql.arch.regs.x0 = st

            def mock_fread_v3(ql):
                ptr, size, nmemb, stream = ql.arch.regs.x0, int(ql.arch.regs.x1), int(ql.arch.regs.x2), ql.arch.regs.x3
                total = size * nmemb
                if stream == 0x77770777:
                    if total > 0 and ptr > 0x1000:
                        ql.mem.write(ptr, os.urandom(min(total, 65536)))
                    ql.arch.regs.x0 = nmemb
                    return
                fd = self.open_streams.get(stream, -1)
                if fd < 0 or total <= 0 or size <= 0:
                    ql.arch.regs.x0 = 0
                    return
                n = self._vfs_read(fd, ptr, total)
                ql.arch.regs.x0 = n // size

            def mock_fread_chk_v3(ql):
                ptr, size, nmemb, stream = ql.arch.regs.x0, int(ql.arch.regs.x2), int(ql.arch.regs.x3), ql.arch.regs.x4
                total = size * nmemb
                if stream == 0x77770777:
                    if total > 0 and ptr > 0x1000:
                        ql.mem.write(ptr, os.urandom(min(total, 65536)))
                    ql.arch.regs.x0 = nmemb
                    return
                fd = self.open_streams.get(stream, -1)
                if fd < 0 or total <= 0 or size <= 0:
                    ql.arch.regs.x0 = 0
                    return
                n = self._vfs_read(fd, ptr, total)
                ql.arch.regs.x0 = n // size

            def _do_fgets(ql, buf_ptr: int, max_n: int, stream: int):
                fd = self.open_streams.get(stream, -1)
                entry = self.open_fds.get(fd)
                if not entry or max_n <= 1:
                    ql.arch.regs.x0 = 0
                    return
                data = entry["data"]
                pos = entry["pos"]
                if pos >= len(data):
                    ql.arch.regs.x0 = 0
                    return
                nl_idx = data.find(b"\n", pos)
                if nl_idx != -1 and (nl_idx - pos + 1) <= (max_n - 1):
                    end_pos = nl_idx + 1
                else:
                    end_pos = min(len(data), pos + max_n - 1)
                line = data[pos:end_pos]
                entry["pos"] = end_pos
                if buf_ptr > 0x1000:
                    ql.mem.write(buf_ptr, line + b"\x00")
                ql.arch.regs.x0 = buf_ptr

            def mock_fgets_v3(ql):
                _do_fgets(ql, ql.arch.regs.x0, int(ql.arch.regs.x1), ql.arch.regs.x2)

            def mock_fgets_chk_v3(ql):
                _do_fgets(ql, ql.arch.regs.x0, int(ql.arch.regs.x2), ql.arch.regs.x3)

            def mock_fclose_v3(ql):
                st = ql.arch.regs.x0
                fd = self.open_streams.pop(st, None)
                if fd is not None:
                    self.open_fds.pop(fd, None)
                ql.arch.regs.x0 = 0

            def mock_access_v3(ql):
                path = self._read_c_string(ql.arch.regs.x0, max_len=512)
                brand = getattr(self, "device_properties", {}).get("ro.product.brand", "samsung").lower()
                if self._is_blacklisted_path(path):
                    res = (-1) & 0xFFFFFFFFFFFFFFFF
                elif path in self.vfs_files or (brand in path.lower() and "/system/" in path) or path in ("/system/bin/sh", "/system/lib64/libc.so", "/sys/fs/selinux"):
                    res = 0
                else:
                    res = (-1) & 0xFFFFFFFFFFFFFFFF
                self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::access({path!r}) -> {0 if res == 0 else -1}")
                ql.arch.regs.x0 = res

            def mock_faccessat_v3(ql):
                path = self._read_c_string(ql.arch.regs.x1, max_len=512)
                brand = getattr(self, "device_properties", {}).get("ro.product.brand", "samsung").lower()
                if self._is_blacklisted_path(path):
                    res = (-1) & 0xFFFFFFFFFFFFFFFF
                elif path in self.vfs_files or (brand in path.lower() and "/system/" in path) or path in ("/system/bin/sh", "/system/lib64/libc.so", "/sys/fs/selinux"):
                    res = 0
                else:
                    res = (-1) & 0xFFFFFFFFFFFFFFFF
                self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::faccessat({path!r}) -> {0 if res == 0 else -1}")
                ql.arch.regs.x0 = res

            def _do_readlink(ql, path: str, buf_ptr: int, bufsiz: int, caller: str):
                target = None
                if "/fd/" in path:
                    try:
                        fd_num = int(path.rsplit("/", 1)[-1])
                        if fd_num in self.open_fds:
                            target = self.open_fds[fd_num]["path"]
                        elif fd_num in (0, 1, 2):
                            target = "/dev/null"
                    except Exception:
                        pass
                elif path.endswith("/exe"):
                    target = "/system/bin/app_process64"
                self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} {caller}({path!r}) -> {target!r}")
                if target and buf_ptr > 0x1000 and bufsiz > 0:
                    b = target.encode("utf-8")[:bufsiz]
                    ql.mem.write(buf_ptr, b)
                    ql.arch.regs.x0 = len(b)
                else:
                    ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF

            def mock_readlink_v3(ql):
                path = self._read_c_string(ql.arch.regs.x0, max_len=512)
                _do_readlink(ql, path, ql.arch.regs.x1, int(ql.arch.regs.x2), "libc::readlink")

            def mock_readlinkat_v3(ql):
                path = self._read_c_string(ql.arch.regs.x1, max_len=512)
                _do_readlink(ql, path, ql.arch.regs.x2, int(ql.arch.regs.x3), "libc::readlinkat")

            # 4. libc::syscall(sysno, a0, a1, a2, a3, a4, a5)
            def mock_libc_syscall_v3(ql):
                sysno = int(ql.arch.regs.x0)
                a0 = ql.arch.regs.x1
                a1 = ql.arch.regs.x2
                a2 = ql.arch.regs.x3
                a3 = ql.arch.regs.x4
                if sysno == 56:  # __NR_openat
                    path = self._read_c_string(a1, max_len=512)
                    fd = self._vfs_open("libc::syscall(56=openat)", path, _lr(ql))
                    ql.arch.regs.x0 = fd if fd >= 0 else ((-1) & 0xFFFFFFFFFFFFFFFF)
                elif sysno == 63:  # __NR_read
                    n = self._vfs_read(int(a0), a1, int(a2))
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::syscall(63=read, fd={hex(a0)}, count={int(a2)}) -> {n}B")
                    ql.arch.regs.x0 = n
                elif sysno == 62:  # __NR_lseek
                    off = int(a1)
                    if off & (1 << 63):
                        off -= (1 << 64)
                    res = self._vfs_lseek(int(a0), off, int(a2) & 0xFFFFFFFF)
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::syscall(62=lseek, fd={hex(a0)}, off={off}, whence={int(a2)}) -> {res}")
                    ql.arch.regs.x0 = res if res >= 0 else ((-1) & 0xFFFFFFFFFFFFFFFF)
                elif sysno == 80:  # __NR_fstat
                    fd = int(a0)
                    if a1 > 0x1000:
                        sz = len(self.open_fds[fd]["data"]) if fd in self.open_fds else self._profile_meta["apk_size"]
                        self._write_vfs_stat_buf(a1, sz)
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::syscall(80=fstat, fd={hex(fd)}) -> 0")
                    ql.arch.regs.x0 = 0
                elif sysno == 57:  # __NR_close
                    self.open_fds.pop(int(a0), None)
                    ql.arch.regs.x0 = 0
                elif sysno == 48:  # __NR_faccessat
                    path = self._read_c_string(a1, max_len=512)
                    ok = (not self._is_blacklisted_path(path)) and (path in self.vfs_files or path == "/sys/fs/selinux")
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::syscall(48=faccessat, {path!r}) -> {0 if ok else -1}")
                    ql.arch.regs.x0 = 0 if ok else ((-1) & 0xFFFFFFFFFFFFFFFF)
                elif sysno == 78:  # __NR_readlinkat
                    path = self._read_c_string(a1, max_len=512)
                    _do_readlink(ql, path, a2, int(a3), "libc::syscall(78=readlinkat)")
                elif sysno == 79:  # __NR_newfstatat
                    path = self._read_c_string(a1, max_len=512)
                    bad = self._is_blacklisted_path(path)
                    if not bad and a2 > 0x1000:
                        sz = len(self.vfs_files[path]) if path in self.vfs_files else self._profile_meta["apk_size"]
                        self._write_vfs_stat_buf(a2, sz)
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::syscall(79=newfstatat, {path!r}) -> {-1 if bad else 0}")
                    ql.arch.regs.x0 = ((-1) & 0xFFFFFFFFFFFFFFFF) if bad else 0
                elif sysno == 178:  # __NR_gettid
                    ql.arch.regs.x0 = self._profile_meta["session_pid"]
                elif sysno == 278:  # __NR_getrandom
                    cnt = min(int(a1), 4096)
                    if a0 > 0x1000 and cnt > 0:
                        ql.mem.write(a0, os.urandom(cnt))
                    ql.arch.regs.x0 = cnt
                else:
                    self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::syscall(sysno={sysno}, a0={hex(a0)}, a1={hex(a1)})")
                    ql.arch.regs.x0 = 0

            orig_fstatat = self.libc_mocks["fstatat"]
            def mock_fstatat_v3(ql):
                path = self._read_c_string(ql.arch.regs.x1, max_len=512)
                self.fs_trace.append(f"[{self.phase}] LR={_lr(ql)} libc::fstatat({path!r})")
                orig_fstatat(ql)

            self.libc_mocks.update({
                "open": mock_open_v3,
                "__open_2": mock_open_v3,
                "openat": mock_openat_v3,
                "__openat_2": mock_openat_v3,
                "read": mock_read_v3,
                "__read_chk": mock_read_v3,
                "lseek": mock_lseek_v3,
                "lseek64": mock_lseek_v3,
                "close": mock_close_v3,
                "fstat": mock_fstat_v3,
                "fstat64": mock_fstat_v3,
                "fopen": mock_fopen_v3,
                "fopen64": mock_fopen_v3,
                "fread": mock_fread_v3,
                "__fread_chk": mock_fread_chk_v3,
                "fgets": mock_fgets_v3,
                "__fgets_chk": mock_fgets_chk_v3,
                "fclose": mock_fclose_v3,
                "access": mock_access_v3,
                "faccessat": mock_faccessat_v3,
                "readlink": mock_readlink_v3,
                "readlinkat": mock_readlinkat_v3,
                "fstatat": mock_fstatat_v3,
                "syscall": mock_libc_syscall_v3,
            })



    class Exp3CollectorSigner(Exp3SyscallSigner):
        _instance = None

        def _setup_libc_mocks(self):
            super()._setup_libc_mocks()

            def mock_realloc_full(ql):
                ptr, size = ql.arch.regs.x0, int(ql.arch.regs.x1)
                aligned = (max(size, 16) + 15) & ~15
                ret = self.curr_heap
                self.curr_heap += aligned
                if ptr > 0x1000 and size > 0:
                    try:
                        data = bytes(self.ql.mem.read(ptr, min(size, 262144)))
                        self.ql.mem.write(ret, data)
                    except Exception:
                        pass
                ql.arch.regs.x0 = ret

            def mock_strlen_full(ql):
                s = self._read_c_string(ql.arch.regs.x0, max_len=262144)
                ql.arch.regs.x0 = len(s.encode("utf-8"))

            def mock_strdup_full(ql):
                s = self._read_c_string(ql.arch.regs.x0, max_len=262144)
                data = s.encode("utf-8") + b"\x00"
                ret = self.curr_heap
                self.curr_heap += (len(data) + 15) & ~15
                self.ql.mem.write(ret, data)
                ql.arch.regs.x0 = ret

            def mock_strcpy_full(ql):
                dest, src = ql.arch.regs.x0, ql.arch.regs.x1
                s = self._read_c_string(src, max_len=262144)
                if dest > 0x1000:
                    self.ql.mem.write(dest, s.encode("utf-8") + b"\x00")
                ql.arch.regs.x0 = dest

            def mock_strncpy_full(ql):
                dest, src, n = ql.arch.regs.x0, ql.arch.regs.x1, int(ql.arch.regs.x2)
                if n > 0 and dest > 0x1000:
                    s = self._read_c_string(src, max_len=min(n, 262144))
                    b = s.encode("utf-8")[:n]
                    if len(b) < n:
                        b = b + b"\x00" * min(n - len(b), 4096)
                    self.ql.mem.write(dest, b)
                ql.arch.regs.x0 = dest

            self.libc_mocks.update({
                "realloc": mock_realloc_full,
                "strlen": mock_strlen_full,
                "__strlen_chk": mock_strlen_full,
                "strdup": mock_strdup_full,
                "strcpy": mock_strcpy_full,
                "__strcpy_chk": mock_strcpy_full,
                "strncpy": mock_strncpy_full,
                "__strncpy_chk": mock_strncpy_full,
                "__strncpy_chk2": mock_strncpy_full,
            })




    class Exp4CleanSigner(Exp3CollectorSigner):
        _instance = None

        def __init__(self, **kwargs):
            self.find_class_log = []
            self.pkg_query_log = []
            self.settings_query_log = []
            self.battery_query_log = []
            super().__init__(**kwargs)

        def refresh_vfs(self):
            super().refresh_vfs()
            self.vfs_files["/proc"] = b""
            self.vfs_files["/proc/self"] = b""
            self.vfs_files["/sys"] = b""

        def _get_jni_arg(self, ql, variant: str, index: int) -> int:
            """
            Đọc chuẩn đối số JNI thứ `index` (0-based) theo đúng chuẩn ARM64 AAPCS64 cho cả 3 biến thể:
              - 'dot' (variadic: Call*Method): arg0..arg4 nằm ở x3..x7, arg5+ nằm ở [sp + (index-5)*8]
              - 'V'   (va_list : Call*MethodV): đọc từ struct __va_list tại x3
              - 'A'   (jvalue* : Call*MethodA): đọc từ mảng jvalue[index] tại x3 + index*8
            """
            if variant == "dot":
                regs = (
                    ql.arch.regs.x3,
                    ql.arch.regs.x4,
                    ql.arch.regs.x5,
                    ql.arch.regs.x6,
                    ql.arch.regs.x7,
                )
                if 0 <= index < 5:
                    return regs[index]
                return ql.mem.read_ptr(ql.arch.regs.sp + (index - 5) * 8)
            elif variant == "A":
                arr_ptr = ql.arch.regs.x3
                return ql.mem.read_ptr(arr_ptr + index * 8) if arr_ptr > 0x1000 else 0
            else:
                return self._unpack_va_arg(ql, ql.arch.regs.x3, index)

        def _is_clean_class(self, cname: str) -> bool:
            if not cname or not cname.isascii():
                return False
            cl = cname.lower()
            if any(bad in cl for bad in BLACKLIST_CLASS_KEYWORDS):
                return False
            return True

        def _setup_jni_vtable(self):
            super()._setup_jni_vtable()
            if self._preload_prefs:
                self.shared_prefs_store.update(self._preload_prefs)

            # 1. VÁ FINDCLASS (JNI idx 6)
            def hook_find_class_clean(ql):
                cname = self._read_c_string(ql.arch.regs.x1, max_len=1024)
                if not self._is_clean_class(cname):
                    self.find_class_log.append((cname, False))
                    self.pending_exception = 0x888800EE
                    ql.arch.regs.x0 = 0
                    return
                self.find_class_log.append((cname, True))
                self.class_id_counter += 1
                cid = self.class_id_counter
                self.class_name_map[cid] = cname
                ql.arch.regs.x0 = cid

            def hook_exc_occurred_auto(ql):
                exc = self.pending_exception
                self.pending_exception = 0
                ql.arch.regs.x0 = exc

            def hook_exc_check_auto(ql):
                has_exc = 1 if self.pending_exception != 0 else 0
                self.pending_exception = 0
                ql.arch.regs.x0 = has_exc

            self.ql.mem.write_ptr(self.env_vtable + (6 * 8), self._make_trampoline("FindClass_exp4", hook_find_class_clean))
            self.ql.mem.write_ptr(self.env_vtable + (15 * 8), self._make_trampoline("ExcOccurred_exp4", hook_exc_occurred_auto))
            self.ql.mem.write_ptr(self.env_vtable + (228 * 8), self._make_trampoline("ExcCheck_exp4", hook_exc_check_auto))

            # 2. VÁ CALLINTMETHOD (JNI idx 49=dot, 50=V, 51=A)
            def make_call_int_hook(variant: str):
                def _hook(ql):
                    x1 = ql.arch.regs.x1
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    cname, mname, msig = minfo
                    arg0 = self._get_jni_arg(ql, variant, 0)
                    arg1 = self._get_jni_arg(ql, variant, 1)

                    if mname == "intValue" and x1 in self.integer_objects:
                        ql.arch.regs.x0 = self.integer_objects[x1]
                        return
                    elif mname == "size" and x1 in self.list_objects:
                        ql.arch.regs.x0 = len(self.list_objects[x1])
                        return
                    elif mname == "getIntExtra":
                        key = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        default_val = int(arg1 & 0xFFFFFFFF)
                        battery_ints = {
                            "level": 78,
                            "scale": 100,
                            "voltage": 4125,
                            "temperature": 315,
                            "status": 3,      # BATTERY_STATUS_DISCHARGING
                            "plugged": 0,     # Unplugged
                            "health": 2,      # BATTERY_HEALTH_GOOD
                            "charge_counter": 3820000,
                            "max_charging_current": 0,
                            "max_charging_voltage": 0,
                        }
                        val = battery_ints.get(key, default_val)
                        self.battery_query_log.append((mname, key, val))
                        ql.arch.regs.x0 = val
                        return
                    elif mname in ("getIntProperty", "getLongProperty"):
                        prop_id = int(arg0 & 0xFFFFFFFF)
                        prop_map = {1: 3820000, 2: -340000, 3: -315000, 4: 78, 5: 14800000000}
                        val = prop_map.get(prop_id, 78)
                        self.battery_query_log.append((mname, prop_id, val))
                        ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF
                        return
                    ql.arch.regs.x0 = 0
                return _hook

            for idx, var in ((49, "dot"), (50, "V"), (51, "A")):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), self._make_trampoline(f"CallInt_exp4_{var}", make_call_int_hook(var)))

            # 3. VÁ CALLOBJECTMETHOD (JNI idx 34=dot, 35=V, 36=A)
            def make_call_obj_hook(variant: str):
                def _hook(ql):
                    x1 = ql.arch.regs.x1
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    cname, mname, msig = minfo
                    arg0 = self._get_jni_arg(ql, variant, 0)
                    arg1 = self._get_jni_arg(ql, variant, 1)

                    if x1 in self.list_objects:
                        items = self.list_objects[x1]
                        if mname == "get":
                            idx_val = int(arg0 & 0xFFFFFFFF)
                            s = items[idx_val] if 0 <= idx_val < len(items) else ""
                            ql.arch.regs.x0 = self._make_jni_string(s)
                            return
                        elif mname == "toArray":
                            self.obj_counter += 1
                            arr_h = self.obj_counter
                            self.list_objects[arr_h] = items
                            ql.arch.regs.x0 = arr_h
                            return

                    if mname == "getStringExtra":
                        key = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        if key == "technology":
                            self.battery_query_log.append((mname, key, "Li-ion"))
                            ql.arch.regs.x0 = self._make_jni_string("Li-ion")
                            return
                        ql.arch.regs.x0 = 0
                        return

                    if x1 in self.intent_objects:
                        s0 = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else hex(arg0)
                        s1 = self.jni_strings[arg1]["text"] if arg1 in self.jni_strings else hex(arg1)
                        self.intent_objects[x1][mname] = (s0, s1)
                        ql.arch.regs.x0 = x1
                        return

                    if mname == "registerReceiver":
                        self.obj_counter += 1
                        bh = self.obj_counter
                        self.intent_objects[bh] = {"action": "android.intent.action.BATTERY_CHANGED"}
                        self.object_class_map[bh] = "android/content/Intent"
                        ql.arch.regs.x0 = bh
                        return
                    elif mname in ("getPackageInfo", "getApplicationInfo"):
                        pkg_name = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        if pkg_name in CLEAN_INSTALLED_PACKAGES:
                            self.pkg_query_log.append((pkg_name, True))
                            ql.arch.regs.x0 = 0x88880009 if mname == "getPackageInfo" else 0x8888000A
                            return
                        self.pkg_query_log.append((pkg_name, False))
                        self.pending_exception = 0x888800EE
                        ql.arch.regs.x0 = 0
                        return
                    elif mname == "getStackTrace":
                        ql.arch.regs.x0 = 0x888800EF
                        return
                    elif mname == "toString" and 0x888800F0 <= x1 < 0x888800F0 + 7:
                        from tune_qiling_parameters import STACK_FRAMES
                        ql.arch.regs.x0 = self._make_jni_string(STACK_FRAMES[x1 - 0x888800F0])
                        return
                    elif mname in ("getApplication", "getApplicationContext"):
                        ql.arch.regs.x0 = 0x88880003
                        return
                    elif mname == "getPackageName":
                        ql.arch.regs.x0 = self._make_jni_string("com.shopee.vn")
                        return
                    elif mname == "getContentResolver":
                        ql.arch.regs.x0 = 0x88880004
                        return
                    elif mname == "getSharedPreferences":
                        ql.arch.regs.x0 = 0x88880005
                        return
                    elif mname == "edit":
                        ql.arch.regs.x0 = 0x88880006
                        return
                    elif mname == "putString":
                        k = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        v = self.jni_strings[arg1]["text"] if arg1 in self.jni_strings else ""
                        self.shared_prefs_store[k] = v
                        ql.arch.regs.x0 = 0x88880006
                        return
                    elif mname == "getString":
                        key_str = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        def_str = self.jni_strings[arg1]["text"] if arg1 in self.jni_strings else ""
                        val_str = self.shared_prefs_store.get(key_str, def_str)
                        ql.arch.regs.x0 = self._make_jni_string(val_str)
                        return
                    elif mname in ("getFilesDir", "getCacheDir", "getDataDir"):
                        ql.arch.regs.x0 = 0x88880007
                        return
                    elif mname in ("getAbsolutePath", "getPath"):
                        ql.arch.regs.x0 = self._make_jni_string("/data/user/0/com.shopee.vn/files")
                        return
                    elif mname == "getPackageManager":
                        ql.arch.regs.x0 = 0x88880008
                        return
                    elif mname == "loadLabel":
                        ql.arch.regs.x0 = self._make_jni_string("Shopee")
                        return
                    elif mname in ("getOriginatingPackageName", "getInstallingPackageName"):
                        ql.arch.regs.x0 = self._make_jni_string("com.android.vending")
                        return
                    else:
                        ql.arch.regs.x0 = 0x88880003
                return _hook

            for idx, var in ((34, "dot"), (35, "V"), (36, "A")):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), self._make_trampoline(f"CallObj_exp4_{var}", make_call_obj_hook(var)))

            # 4. VÁ CALLSTATICOBJECTMETHOD (JNI idx 114=dot, 115=V, 116=A)
            def make_static_obj_hook(variant: str):
                def _hook(ql):
                    mid = ql.arch.regs.x2
                    minfo = self.method_map.get(mid, ("?", "?", "?"))
                    cname, mname, msig = minfo
                    props = getattr(self, "device_properties", {})

                    if mname == "getString":
                        arg0 = self._get_jni_arg(ql, variant, 0)
                        arg1 = self._get_jni_arg(ql, variant, 1)
                        setting_key = ""
                        if arg1 in self.jni_strings:
                            setting_key = self.jni_strings[arg1]["text"]
                        elif arg0 in self.jni_strings:
                            setting_key = self.jni_strings[arg0]["text"]

                        aid = props.get("android_id", "9b8c7d6e5f4a3b2c")
                        boot_ts_ms = str((self._profile_meta["install_ts_sec"] - 45 * 86400) * 1000)

                        if setting_key == "android_id":
                            val = aid
                        elif setting_key in (
                            "adb_enabled",
                            "adb_wifi_enabled",
                            "development_settings_enabled",
                            "wait_for_debugger",
                            "mock_location",
                            "allow_mock_location",
                            "stay_on_while_plugged_in",
                            "lockscreen.disabled",
                            "bluetooth_on",
                            "install_non_market_apps",
                            "accessibility_enabled",
                            "touch_exploration_enabled",
                        ):
                            val = "0"
                        elif setting_key in (
                            "wifi_on",
                            "cell_on",
                            "usb_mass_storage_enabled",
                            "mobile_data",
                            "data_roaming",
                            "auto_time",
                            "auto_time_zone",
                            "flashlight_available",
                        ):
                            val = "1"
                        elif setting_key == "system_locales":
                            val = "vi-VN"
                        elif setting_key == "font_scale":
                            val = "1.0"
                        elif setting_key == "enabled_accessibility_services":
                            val = ""
                        elif setting_key in ("default_input_method", "enabled_input_methods"):
                            val = "com.samsung.android.honeyboard/.service.HoneyBoardService"
                        elif "boot_time" in setting_key or "timestamp_ms" in setting_key:
                            val = boot_ts_ms
                        else:
                            val = "0"

                        self.settings_query_log.append((cname, setting_key, val))
                        ql.arch.regs.x0 = self._make_jni_string(val)
                        return

                    if mname == "currentActivityThread":
                        ql.arch.regs.x0 = 0x88880002
                        return
                    elif mname in ("vuwuuuvv", "vuwuuuvw", "vuwuuuwv"):
                        arg0 = self._get_jni_arg(ql, variant, 0) & 0xFFFFFFFF
                        arg1 = self._get_jni_arg(ql, variant, 1) if mname in ("vuwuuuvv", "vuwuuuwv") else 0
                        arg2 = self._get_jni_arg(ql, variant, 2) if mname == "vuwuuuwv" else 0
                        if arg1 in self.integer_objects:
                            arg1_val = self.integer_objects[arg1]
                        elif arg1 in self.jni_strings:
                            arg1_val = self.jni_strings[arg1]["text"]
                        elif arg1 in self.intent_objects:
                            arg1_val = f"Intent({self.intent_objects[arg1]})"
                        else:
                            arg1_val = hex(arg1)
                        arg2_val = self.jni_strings[arg2]["text"] if arg2 in self.jni_strings else hex(arg2)

                        if mname == "vuwuuuwv":
                            if arg0 in (20, 50):
                                self.shared_prefs_store[str(arg1_val)] = str(arg2_val)
                                ql.arch.regs.x0 = self._make_integer_object(1)
                                return
                            elif arg0 in (39, 40):
                                ql.arch.regs.x0 = self._make_list_object([])
                                return
                            ql.arch.regs.x0 = 0
                            return

                        if arg0 == 16:
                            ql.arch.regs.x0 = 0x88880003
                            return
                        elif arg0 == 17:
                            val = self.shared_prefs_store.get(str(arg1_val), "")
                            ql.arch.regs.x0 = self._make_jni_string(val)
                            return
                        elif arg0 == 74:
                            ql.arch.regs.x0 = self._make_jni_string(getattr(self, "device_token", ""))
                            return
                        elif arg0 == 78:
                            ql.arch.regs.x0 = self._make_jni_string(props.get("mmpid", "8b3f4e1a-9c2d-4f6b-a1e5-7d8c9b0a1f2e"))
                            return
                        elif arg0 == 4140:
                            ql.arch.regs.x0 = self._make_jni_string(props.get("gsf_id", "3A7F9B2C1D4E5F60"))
                            return
                        elif arg0 in (18, 19):
                            ql.arch.regs.x0 = self._make_boolean_object(True)
                            return
                        elif arg0 == 26:
                            ql.arch.regs.x0 = self._make_jni_string("")
                            return
                        elif arg0 == 36:
                            ql.arch.regs.x0 = self._make_jni_string("com.shopee.vn")
                            return
                        elif arg0 == 37:
                            ql.arch.regs.x0 = self._make_jni_string(self._profile_meta["apk_base_path"])
                            return
                        elif arg0 == 38:
                            ql.arch.regs.x0 = self._make_jni_string("com.shopee.vn")
                            return
                        elif arg0 == 46:
                            ql.arch.regs.x0 = self._make_jni_string("3")
                            return
                        elif arg0 == 47:
                            ql.arch.regs.x0 = self._make_integer_object(0)
                            return
                        elif arg0 in (73, 75):
                            ql.arch.regs.x0 = self._make_jni_string("")
                            return
                        elif arg0 == 80:
                            ql.arch.regs.x0 = self._make_jni_string("1")
                            return
                        elif arg0 == 21:
                            ql.arch.regs.x0 = self._make_list_object(["sec_touchscreen", "sec_e-pen", "pon_qpnp", "pmic_pwrkey"])
                            return
                        elif arg0 == 23:
                            libs = [
                                "libshpssdk.so", "libmmkv.so", "libc++_shared.so",
                                "libreactnativejni.so", "libfbjni.so", "libhermes.so",
                                "libfolly_runtime.so", "libglog.so", "libyoga.so",
                                "libimagepipeline.so", "libjsc.so", "libszstone.so",
                            ]
                            ql.arch.regs.x0 = self._make_list_object(libs)
                            return
                        elif arg0 == 35:
                            wlist = [
                                (f"{w['ssid']},{w['bssid']}" if isinstance(w, dict) else str(w))
                                for w in props.get("wifi_list", [])[:2]
                            ]
                            if not wlist:
                                wlist = ["Viettel_5G_Home,c8:3a:35:41:b2:10", "VNPT_Family,a4:2b:b0:91:12:4c"]
                            ql.arch.regs.x0 = self._make_list_object(wlist)
                            return
                        elif arg0 == 41:
                            ql.arch.regs.x0 = self._make_jni_string(props.get("gl_renderer", "Adreno (TM) 730"))
                            return
                        elif arg0 == 42:
                            imes = props.get("ime_list") or ["com.samsung.android.honeyboard"]
                            ql.arch.regs.x0 = self._make_list_object(imes)
                            return
                        elif arg0 == 51:
                            pkg_str = str(arg1_val)
                            base_ts = self._profile_meta["install_ts_ms"]
                            pkg_offsets = {
                                "com.google.android.gms": (-90 * 86400 * 1000, 12 * 86400 * 1000),
                                "com.android.vending": (-90 * 86400 * 1000, 8 * 86400 * 1000),
                                "com.sec.android.app.samsungapps": (-90 * 86400 * 1000, 15 * 86400 * 1000),
                                "com.facebook.orca": (-40 * 86400 * 1000, 5 * 86400 * 1000),
                                "com.instagram.android": (-35 * 86400 * 1000, 4 * 86400 * 1000),
                                "com.whatsapp": (-50 * 86400 * 1000, 10 * 86400 * 1000),
                                "com.google.android.youtube": (-90 * 86400 * 1000, 6 * 86400 * 1000),
                                "com.facebook.katana": (-45 * 86400 * 1000, 7 * 86400 * 1000),
                            }
                            off_inst, delta_upd = pkg_offsets.get(pkg_str, (-30 * 86400 * 1000, 3 * 86400 * 1000))
                            ql.arch.regs.x0 = self._make_jni_string(f"{base_ts + off_inst}-{delta_upd}")
                            return
                        ql.arch.regs.x0 = self._make_jni_string("")
                        return
                    ql.arch.regs.x0 = 0
                return _hook

            for idx, var in ((114, "dot"), (115, "V"), (116, "A")):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), self._make_trampoline(f"CallStaticObj_exp4_{var}", make_static_obj_hook(var)))

        def _write_path_stat_buf(self, stat_buf: int, path: str, size_override: int | None = None):
            meta = self._profile_meta
            st = bytearray(128)
            is_proc = path == "/proc" or path.startswith("/proc/")
            is_sys = path == "/sys" or path.startswith("/sys/")
            st_dev = 0x16 if is_proc else (0x17 if is_sys else 0xFE01)
            inode = (20000 + (abs(hash(path)) % 50000)) if (is_proc or is_sys) else (120000 + (meta["app_uid"] * 17))
            mode = 0o040555 if path in ("/proc", "/sys", "/proc/self") else 0o100444
            fsize = size_override if size_override is not None else (0 if (is_proc or is_sys) else meta["apk_size"])
            struct.pack_into("<QQI", st, 0, st_dev, inode, mode)
            struct.pack_into("<q", st, 48, fsize)
            ts = meta["install_ts_sec"]
            struct.pack_into("<qqqq", st, 72, ts, 0, ts + 120, 0)
            self.ql.mem.write(stat_buf, bytes(st))

        def _setup_libc_mocks(self):
            super()._setup_libc_mocks()

            def mock_stat_clean(ql):
                path = self._read_c_string(ql.arch.regs.x0, max_len=1024)
                stat_buf = ql.arch.regs.x1
                if self._is_blacklisted_path(path):
                    ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF
                    return
                if stat_buf > 0x1000:
                    vdata = self.vfs_files.get(path)
                    self._write_path_stat_buf(stat_buf, path, len(vdata) if vdata is not None else None)
                ql.arch.regs.x0 = 0

            def mock_fstatat_clean(ql):
                path = self._read_c_string(ql.arch.regs.x1, max_len=1024)
                stat_buf = ql.arch.regs.x2
                if self._is_blacklisted_path(path):
                    ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF
                    return
                if stat_buf > 0x1000:
                    vdata = self.vfs_files.get(path)
                    self._write_path_stat_buf(stat_buf, path, len(vdata) if vdata is not None else None)
                ql.arch.regs.x0 = 0

            def mock_fstat_clean(ql):
                fd = int(ql.arch.regs.x0)
                stat_buf = ql.arch.regs.x1
                info = self.open_fds.get(fd)
                path = info["path"] if info else ""
                fsize = len(info["data"]) if (info and not info.get("is_urandom")) else None
                if stat_buf > 0x1000:
                    self._write_path_stat_buf(stat_buf, path, fsize)
                ql.arch.regs.x0 = 0

            orig_syscall = self.libc_mocks["syscall"]

            def mock_syscall_clean(ql):
                sysno = int(ql.arch.regs.x0)
                a0 = ql.arch.regs.x1
                a1 = ql.arch.regs.x2
                a2 = ql.arch.regs.x3
                if sysno == 80:  # __NR_fstat
                    fd = int(a0)
                    info = self.open_fds.get(fd)
                    path = info["path"] if info else ""
                    fsize = len(info["data"]) if (info and not info.get("is_urandom")) else None
                    if a1 > 0x1000:
                        self._write_path_stat_buf(a1, path, fsize)
                    ql.arch.regs.x0 = 0
                    return
                elif sysno == 79:  # __NR_newfstatat
                    path = self._read_c_string(a1, max_len=1024)
                    if self._is_blacklisted_path(path):
                        ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF
                        return
                    if a2 > 0x1000:
                        vdata = self.vfs_files.get(path)
                        self._write_path_stat_buf(a2, path, len(vdata) if vdata is not None else None)
                    ql.arch.regs.x0 = 0
                    return
                orig_syscall(ql)

            self.libc_mocks.update({
                "stat": mock_stat_clean,
                "lstat": mock_stat_clean,
                "fstat": mock_fstat_clean,
                "fstat64": mock_fstat_clean,
                "fstatat": mock_fstatat_clean,
                "syscall": mock_syscall_clean,
            })

        def execute_command(self, cmd_code: int, param_str: str = ""):
            self.pending_exception = 0
            return super().execute_command(cmd_code, param_str=param_str)

        def sign_request(self, url: str, body_bytes: bytes) -> dict:
            self.pending_exception = 0
            return super().sign_request(url, body_bytes)



    class Exp4EParitySigner(Exp4CleanSigner):
        _instance = None

        def __init__(self, init_props: dict | None = None, init_profile_name: str = "exp4e_clean", **kwargs):
            self._init_props_override = dict(init_props) if init_props else None
            self._init_profile_name = init_profile_name
            self.sysprop_queries = []
            self.clean_sysprops = {}
            self.stat_queries = []
            super().__init__(**kwargs)

        def set_profile(self, profile_name: str, profile_base_dir: str | None = None):
            super().set_profile(profile_name, profile_base_dir=profile_base_dir)
            if getattr(self, "_init_props_override", None):
                self.profile_name = self._init_profile_name
                self.device_properties = dict(self._init_props_override)
                self._profile_meta = _build_profile_meta(self.profile_name, self.device_properties)
                self.device_token = ""
            self.clean_sysprops = build_s22_complete_sysprops(self.device_properties, self._profile_meta)

        def refresh_vfs(self):
            super().refresh_vfs()
            self.vfs_files["/proc"] = b"proc"
            self.vfs_files["/proc/"] = b"proc"
            self.vfs_files["/proc/self"] = b"self"
            self.vfs_files["/sys"] = b"sys"
            self.clean_sysprops = build_s22_complete_sysprops(self.device_properties, self._profile_meta)

        def _write_path_stat_buf(self, stat_buf: int, path: str, size_override: int | None = None):
            norm = (path or "").rstrip("/") or "/"
            self.stat_queries.append((path, norm))
            meta = self._profile_meta
            st = bytearray(128)
            is_proc = norm == "/proc" or norm.startswith("/proc/")
            is_sys = norm == "/sys" or norm.startswith("/sys/")
            st_dev = 0x16 if is_proc else (0x17 if is_sys else 0xFE01)
            inode = (1 if norm == "/proc" else (20000 + (abs(hash(norm)) % 50000))) if (is_proc or is_sys) else (120000 + (meta["app_uid"] * 17))
            mode = 0o040555 if norm in ("/proc", "/sys", "/proc/self") else 0o100444
            fsize = size_override if size_override is not None else (0 if (is_proc or is_sys) else meta["apk_size"])
            struct.pack_into("<QQI", st, 0, st_dev, inode, mode)
            struct.pack_into("<I", st, 16, mode)
            struct.pack_into("<q", st, 48, fsize)
            ts = meta["install_ts_sec"]
            struct.pack_into("<qqqq", st, 72, ts, 0, ts + 120, 0)
            self.ql.mem.write(stat_buf, bytes(st))

        def _setup_jni_vtable(self):
            super()._setup_jni_vtable()

            # 1. VÁ GetStaticObjectField (JNI idx 145):
            #    Đọc chuẩn từ self.static_field_map (do hook_get_static_field_id ghi vào)
            def hook_get_static_obj_field_4e(ql):
                info = self.static_field_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                cname, fname, fsig = info
                props = getattr(self, "device_properties", {})
                if fname in ("SUPPORTED_ABIS", "SUPPORTED_64_BIT_ABIS", "SUPPORTED_32_BIT_ABIS"):
                    ql.arch.regs.x0 = 0x888800E0
                    return
                if fname in STATIC_STRING_FIELDS:
                    ql.arch.regs.x0 = self._make_jni_string(STATIC_STRING_FIELDS[fname])
                    return
                Build_map = {
                    "BRAND": props.get("ro.product.brand", "samsung"),
                    "MODEL": props.get("ro.product.model", "SM-S908U1"),
                    "MANUFACTURER": props.get("ro.product.manufacturer", "samsung"),
                    "DEVICE": props.get("ro.product.device", "b0q"),
                    "PRODUCT": props.get("ro.product.name", "b0quew"),
                    "BOARD": props.get("ro.product.board", "taro"),
                    "HARDWARE": props.get("ro.hardware", "qcom"),
                    "FINGERPRINT": props.get("ro.build.fingerprint", ""),
                    "DISPLAY": props.get("ro.build.display.id", ""),
                    "ID": props.get("ro.build.id", "UP1A.231005.007"),
                    "TAGS": props.get("ro.build.tags", "release-keys"),
                    "TYPE": props.get("ro.build.type", "user"),
                    "USER": props.get("ro.build.user", "dpi"),
                    "HOST": props.get("ro.build.host", "SWDD6214"),
                    "RELEASE": props.get("ro.build.version.release", "14"),
                    "INCREMENTAL": props.get("ro.build.version.incremental", "S908U1UES4DXD1"),
                    "CPU_ABI": "arm64-v8a",
                    "CPU_ABI2": "",
                    "SERIAL": "unknown",
                    "BOOTLOADER": props.get("ro.build.version.incremental", "S908U1UES4DXD1"),
                    "RADIO": props.get("ro.build.version.incremental", "S908U1UES4DXD1"),
                    "SOC_MANUFACTURER": "QTI",
                    "SOC_MODEL": "SM8450",
                }
                if fname in Build_map:
                    ql.arch.regs.x0 = self._make_jni_string(Build_map[fname])
                    return
                if fsig == "Ljava/lang/String;" and fname and fname != "?":
                    ql.arch.regs.x0 = self._make_jni_string(fname.lower())
                    return
                ql.arch.regs.x0 = 0

            self.ql.mem.write_ptr(
                self.env_vtable + (145 * 8),
                self._make_trampoline("GetStaticObjField_4e", hook_get_static_obj_field_4e),
            )

            # 2. VÁ CallDoubleMethod (JNI idx 58, 59, 60): Ghi 5000.0 vào thanh ghi FPU D0 của Unicorn ARM64
            def hook_call_double_4e(ql):
                bits = struct.unpack("<Q", struct.pack("<d", 5000.0))[0]
                try:
                    ql.uc.reg_write(UC_ARM64_REG_D0, bits)
                except Exception:
                    pass
                ql.arch.regs.x0 = bits

            t_cd = self._make_trampoline("CallDouble_4e", hook_call_double_4e)
            for idx in (58, 59, 60):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_cd)

        def _setup_libc_mocks(self):
            super()._setup_libc_mocks()

            def mock_system_property_get_4e(ql):
                key_ptr = ql.arch.regs.x0
                out_ptr = ql.arch.regs.x1
                key = self._read_c_string(key_ptr, max_len=256)
                val = self.clean_sysprops.get(key, "")
                self.sysprop_queries.append((getattr(self, "phase", "init"), key, val))
                val_bytes = val.encode("utf-8") + b"\x00"
                if out_ptr > 0x1000:
                    ql.mem.write(out_ptr, val_bytes)
                ql.arch.regs.x0 = len(val_bytes) - 1

            self.libc_mocks["__system_property_get"] = mock_system_property_get_4e



    class Exp9UnifiedLiveSigner(Exp4EParitySigner):
        """
        Kế thừa Exp4EParitySigner và áp dụng toàn bộ 61 bản vá kỹ thuật từ EXP6/EXP7/EXP8
        trực tiếp vào Qiling ARM64 khi chạy `libshpssdk.so`.
        """
        _instance = None

        def __init__(
            self,
            init_props: dict | None = None,
            init_profile_name: str = "exp9_clean",
            pre_init_mode: str = "19_tags",
            **kwargs,
        ):
            self.pre_init_mode = pre_init_mode
            self.open_dirs = {}  # dir_ptr -> {"path": str, "entries": list, "idx": int, "fd": int, "dirent_buf": int}
            self.next_dir_ptr = 0x77100000
            self.vfs_dirs = {
                "/", "/proc", "/proc/self", "/proc/self/fd", "/proc/self/task",
                "/proc/net", "/sys", "/sys/class", "/sys/devices", "/dev",
                "/system", "/system/bin", "/system/lib64", "/vendor",
                "/data", "/data/app", "/data/user", "/data/user/0",
                "/data/user/0/com.shopee.vn", "/data/data/com.shopee.vn",
                "/storage", "/storage/emulated", "/storage/emulated/0",
            }
            self.jni_call_trace = {
                "GetIntField": [],
                "GetLongField": [],
                "GetFloatField": [],
                "GetStaticIntField": [],
                "CallLongMethod": [],
                "CallStaticIntMethod": [],
                "CallStaticLongMethod": [],
                "CallBooleanMethod": [],
                "uname_called": 0,
                "opendir_called": [],
                "statx_called": [],
                "fstatat_called": [],
            }
            super().__init__(init_props=init_props, init_profile_name=init_profile_name, **kwargs)

        def _build_sysprops_for_mode(self) -> dict:
            if self.pre_init_mode == "19_tags":
                sp = build_s22_system_properties(self.device_properties)
                aid = self.device_properties.get("android_id", "9b8c7d6e5f4a3b2c")
                sp["net.hostname"] = f"android-{hashlib.md5((aid + '_host').encode()).hexdigest()[:16]}"
                sp["ro.boot.wificountrycode"] = "VN"
                sp["gsm.sim.operator.iso-country"] = "vn"
                sp["gsm.operator.iso-country"] = "vn"
                sp["ro.product.name"] = "b0quew"
                return sp
            sp = build_s22_complete_sysprops(self.device_properties, self._profile_meta)
            sp["ro.product.name"] = "b0quew"
            return sp

        def set_profile(self, profile_name: str, profile_base_dir: str | None = None):
            super().set_profile(profile_name, profile_base_dir=profile_base_dir)
            self.clean_sysprops = self._build_sysprops_for_mode()

        def refresh_vfs(self):
            super().refresh_vfs()
            # Không để /proc là file 4 byte b"proc" trong vfs_files
            for dkey in ("/proc", "/proc/", "/proc/self", "/sys"):
                self.vfs_files.pop(dkey, None)
            self.clean_sysprops = self._build_sysprops_for_mode()

        def _get_device_id_for_path(self, path: str) -> int:
            p = (path or "").rstrip("/") or "/"
            if p == "/proc" or p.startswith("/proc/"):
                return 0x16  # makedev(0, 22) -> "0:22"
            if p == "/sys" or p.startswith("/sys/"):
                return 0x15  # makedev(0, 21) -> "0:21"
            if p.startswith("/data") or p.startswith("/storage") or p.startswith("/sdcard"):
                return 0xFE03
            return 0xFE01

        def _write_path_stat_buf(self, stat_buf: int, path: str, size_override: int | None = None):
            """
            [FIX EXP6-03:D-03..D-08] Ghi đầy đủ 128-byte ARM64 `struct stat`:
              +0   st_dev     (u64)
              +8   st_ino     (u64)
              +16  st_mode    (u32)
              +20  st_nlink   (u32)
              +24  st_uid     (u32)
              +28  st_gid     (u32)
              +32  st_rdev    (u64)
              +48  st_size    (i64)
              +56  st_blksize (i32)
              +64  st_blocks  (i64)
              +72  st_atime   (i64), +80 st_atime_nsec (i64)
              +88  st_mtime   (i64), +96 st_mtime_nsec (i64)
              +104 st_ctime   (i64), +112 st_ctime_nsec (i64)
            """
            norm = (path or "").rstrip("/") or "/"
            self.stat_queries.append((path, norm))
            meta = self._profile_meta
            ts = meta["install_ts_sec"]
            app_uid = meta["app_uid"]

            is_dir = (
                norm in self.vfs_dirs
                or norm in ("/proc", "/sys", "/dev", "/data", "/system", "/vendor", "/storage")
                or any(k.startswith(norm + "/") for k in self.vfs_files)
            )
            st_dev = self._get_device_id_for_path(norm)
            st_ino = 1 if norm == "/proc" else ((int(hashlib.sha256(norm.encode()).hexdigest()[:8], 16) & 0x7FFFFFFF) or 1000)

            if norm == "/proc" or norm.startswith("/proc/") or norm == "/sys" or norm.startswith("/sys/"):
                uid = app_uid if norm.startswith("/proc/self") else 0
                gid = uid
                st_mode = (0o040000 | 0o555) if is_dir else (0o100000 | 0o444)
                fsize = 0 if not is_dir else 0
                ts_a = ts - 45 * 86400
                ts_m = ts_a
                ts_c = ts_a
            elif "com.shopee.vn" in norm and not norm.endswith("base.apk"):
                uid = app_uid
                gid = app_uid
                st_mode = (0o040000 | 0o700) if is_dir else (0o100000 | 0o600)
                fsize = size_override if size_override is not None else (4096 if is_dir else 128)
                ts_a = ts + 180
                ts_m = ts + 120
                ts_c = ts + 120
            else:
                uid = 1000 if norm.endswith("base.apk") else 0
                gid = uid
                st_mode = (0o040000 | 0o755) if is_dir else (0o100000 | 0o644)
                fsize = size_override if size_override is not None else (4096 if is_dir else meta["apk_size"])
                st_ino = (120000 + (app_uid * 17)) if norm.endswith("base.apk") else st_ino
                ts_a = ts
                ts_m = ts + 120
                ts_c = ts + 120

            st_nlink = 2 if is_dir else 1
            st_blksize = 4096
            st_blocks = (fsize + 511) // 512
            nsec = (st_ino % 900000000) + 100000000

            st = bytearray(128)
            struct.pack_into("<Q", st, 0, st_dev)
            struct.pack_into("<Q", st, 8, st_ino)
            struct.pack_into("<I", st, 16, st_mode)
            struct.pack_into("<I", st, 20, st_nlink)
            struct.pack_into("<I", st, 24, uid)
            struct.pack_into("<I", st, 28, gid)
            struct.pack_into("<Q", st, 32, 0)
            struct.pack_into("<q", st, 48, fsize)
            struct.pack_into("<i", st, 56, st_blksize)
            struct.pack_into("<q", st, 64, st_blocks)
            struct.pack_into("<q", st, 72, ts_a)
            struct.pack_into("<q", st, 80, nsec)
            struct.pack_into("<q", st, 88, ts_m)
            struct.pack_into("<q", st, 96, nsec)
            struct.pack_into("<q", st, 104, ts_c)
            struct.pack_into("<q", st, 112, nsec)
            self.ql.mem.write(stat_buf, bytes(st))

        def _write_path_statx_buf(self, buf_ptr: int, path: str):
            norm = (path or "").rstrip("/") or "/"
            meta = self._profile_meta
            ts = meta["install_ts_sec"]
            app_uid = meta["app_uid"]
            is_dir = (
                norm in self.vfs_dirs
                or norm in ("/proc", "/sys", "/dev", "/data", "/system", "/vendor", "/storage")
                or any(k.startswith(norm + "/") for k in self.vfs_files)
            )
            st_dev = self._get_device_id_for_path(norm)
            dev_major = (st_dev >> 8) & 0xFF
            dev_minor = st_dev & 0xFF
            st_ino = 1 if norm == "/proc" else ((int(hashlib.sha256(norm.encode()).hexdigest()[:8], 16) & 0x7FFFFFFF) or 1000)
            st_mode = (0o040000 | 0o555) if (is_dir and norm.startswith("/proc")) else ((0o040000 | 0o755) if is_dir else (0o100000 | 0o644))
            fsize = 0 if norm.startswith("/proc") else (4096 if is_dir else meta["apk_size"])
            uid = app_uid if "com.shopee.vn" in norm else 0

            buf = bytearray(256)
            struct.pack_into("<I", buf, 0, 0x000007FF)
            struct.pack_into("<I", buf, 4, 4096)
            struct.pack_into("<I", buf, 16, 2 if is_dir else 1)
            struct.pack_into("<I", buf, 20, uid)
            struct.pack_into("<I", buf, 24, uid)
            struct.pack_into("<H", buf, 28, st_mode & 0xFFFF)
            struct.pack_into("<Q", buf, 32, st_ino)
            struct.pack_into("<Q", buf, 40, fsize)
            struct.pack_into("<Q", buf, 48, (fsize + 511) // 512)
            for off, tval in ((64, ts), (80, ts), (96, ts + 120), (112, ts + 120)):
                struct.pack_into("<q", buf, off, tval)
                struct.pack_into("<I", buf, off + 8, 123456789)
            struct.pack_into("<I", buf, 136, dev_major)
            struct.pack_into("<I", buf, 140, dev_minor)
            self.ql.mem.write(buf_ptr, bytes(buf))

        def _vfs_open(self, caller: str, path: str, lr_rva: str) -> int:
            norm = self._normalize_vfs_path(path)
            if norm in self.vfs_dirs or norm in ("/proc", "/sys", "/proc/self"):
                self.fd_counter += 1
                fd = self.fd_counter
                self.open_fds[fd] = {"path": norm, "data": b"", "pos": 0, "is_urandom": False, "is_dir": True}
                self.fs_trace.append(f"[{self.phase}] LR={lr_rva} {caller}({path!r}) -> dir_fd={hex(fd)}")
                return fd
            return super()._vfs_open(caller, norm or path, lr_rva)

        def _normalize_vfs_path(self, path: str) -> str:
            if not path:
                return ""
            p = path.strip()
            while "//" in p:
                p = p.replace("//", "/")
            pid_str = str(self._profile_meta.get("session_pid", 28540))
            if p == f"/proc/{pid_str}":
                p = "/proc/self"
            elif p.startswith(f"/proc/{pid_str}/"):
                p = "/proc/self/" + p[len(f"/proc/{pid_str}/"):]
            if len(p) > 1 and p.endswith("/"):
                p = p.rstrip("/")
            return p

        def _resolve_dirfd_path(self, dirfd: int, rel_path: str, flags: int = 0) -> str:
            dirfd_s = dirfd if dirfd < 0x80000000 else dirfd - 0x100000000
            if rel_path.startswith("/"):
                return self._normalize_vfs_path(rel_path)
            base_path = ""
            if dirfd_s in self.open_fds:
                base_path = self.open_fds[dirfd_s].get("path", "")
            if not rel_path:
                if (flags & 0x1000) or base_path:
                    return base_path or "/proc"
                return ""
            if base_path:
                return self._normalize_vfs_path(base_path.rstrip("/") + "/" + rel_path)
            return self._normalize_vfs_path(rel_path)

        def _setup_jni_vtable(self):
            super()._setup_jni_vtable()

            def _get_field_info(fid: int):
                if fid in getattr(self, "field_name_map", {}):
                    info = self.field_name_map[fid]
                    if len(info) == 2:
                        return "InstanceField", info[0], info[1]
                    return info[0], info[1], info[2]
                if fid in getattr(self, "static_field_map", {}):
                    return self.static_field_map[fid]
                return "?", "?", "?"

            # ------------------------------------------------------------------
            # 1. VÁ GetIntField (JNI idx 100): DisplayMetrics / Point / ApplicationInfo / Build
            # ------------------------------------------------------------------
            def hook_get_int_field_v9(ql):
                fid = ql.arch.regs.x2
                cname, fname, _ = _get_field_info(fid)

                if self.current_mock_obj and fname and hasattr(self.current_mock_obj, fname):
                    val = getattr(self.current_mock_obj, fname, 0)
                elif fname in ("widthPixels", "x"):
                    val = 1080
                elif fname in ("heightPixels", "y"):
                    val = 2316
                elif fname == "densityDpi":
                    val = 450
                elif fname in ("SDK_INT", "sdk_int", "targetSdkVersion", "minSdkVersion"):
                    val = 34
                elif fname == "flags":
                    val = 0x208044
                elif fname == "uid":
                    val = self._profile_meta["app_uid"]
                elif fname == "versionCode":
                    val = 38338
                elif fname in ("status", "health"):
                    val = 2
                elif fname == "level":
                    val = 78
                elif fname == "scale":
                    val = 100
                elif fname == "temperature":
                    val = 295
                elif fname == "voltage":
                    val = 3850
                elif fname in ("type", "orientation", "rotation"):
                    val = 1
                else:
                    val = 0

                if len(self.jni_call_trace["GetIntField"]) < 80:
                    self.jni_call_trace["GetIntField"].append(f"{cname}.{fname}={val}")
                ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF

            self.ql.mem.write_ptr(
                self.env_vtable + (100 * 8),
                self._make_trampoline("GetIntField_v9", hook_get_int_field_v9),
            )

            # ------------------------------------------------------------------
            # 2. VÁ GetLongField (JNI idx 101): Sửa Tag 35 (totalMem / availMem vs firstInstallTime)
            # ------------------------------------------------------------------
            def hook_get_long_field_v9(ql):
                fid = ql.arch.regs.x2
                cname, fname, _ = _get_field_info(fid)

                if fname == "totalMem":
                    val = 12 * 1024**3  # 12 GB RAM
                elif fname in ("availMem", "freeMem"):
                    val = 5 * 1024**3 + 312 * 1024**2
                elif fname == "threshold":
                    val = 256 * 1024**2
                elif fname in ("firstInstallTime", "lastUpdateTime"):
                    val = self._profile_meta["install_ts_ms"]
                else:
                    val = self._profile_meta["install_ts_ms"]

                if len(self.jni_call_trace["GetLongField"]) < 60:
                    self.jni_call_trace["GetLongField"].append(f"{cname}.{fname}={val}")
                ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF

            self.ql.mem.write_ptr(
                self.env_vtable + (101 * 8),
                self._make_trampoline("GetLongField_v9", hook_get_long_field_v9),
            )

            # ------------------------------------------------------------------
            # 3. VÁ GetFloatField (JNI idx 102) & CallFloatMethod (55..57) -> UC_ARM64_REG_S0
            #    Sửa Tag 82 (`DisplayMetrics.density = 2.8125`, `xdpi = 442.45`)
            # ------------------------------------------------------------------
            def hook_get_float_field_v9(ql):
                fid = ql.arch.regs.x2
                cname, fname, _ = _get_field_info(fid)
                if fname in ("density", "scaledDensity"):
                    fval = 2.8125
                elif fname in ("xdpi", "ydpi"):
                    fval = 442.45
                else:
                    fval = 2.8125

                if len(self.jni_call_trace["GetFloatField"]) < 60:
                    self.jni_call_trace["GetFloatField"].append(f"{cname}.{fname}={fval}")
                bits = struct.unpack("<I", struct.pack("<f", fval))[0]
                try:
                    ql.uc.reg_write(UC_ARM64_REG_S0, bits)
                except Exception:
                    pass
                ql.arch.regs.x0 = bits

            self.ql.mem.write_ptr(
                self.env_vtable + (102 * 8),
                self._make_trampoline("GetFloatField_v9", hook_get_float_field_v9),
            )

            def hook_call_float_v9(ql):
                bits = struct.unpack("<I", struct.pack("<f", 60.0))[0]
                try:
                    ql.uc.reg_write(UC_ARM64_REG_S0, bits)
                except Exception:
                    pass
                ql.arch.regs.x0 = bits

            t_cf = self._make_trampoline("CallFloat_v9", hook_call_float_v9)
            for idx in (55, 56, 57):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_cf)

            # ------------------------------------------------------------------
            # 4. VÁ CallLongMethod (JNI idx 52=dot, 53=V, 54=A)
            #    Sửa Tag 55 (BatteryManager.getLongProperty) & Storage / File
            # ------------------------------------------------------------------
            def make_call_long_hook(variant: str):
                def _hook(ql):
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    cname, mname, _ = minfo
                    arg0 = self._get_jni_arg(ql, variant, 0)
                    if mname == "getLongProperty":
                        prop_id = int(arg0 & 0xFFFFFFFF)
                        prop_map = {
                            1: 3820000,      # BATTERY_PROPERTY_CHARGE_COUNTER
                            2: -340000,      # BATTERY_PROPERTY_CURRENT_NOW
                            3: -315000,      # BATTERY_PROPERTY_CURRENT_AVERAGE
                            4: 78,           # BATTERY_PROPERTY_CAPACITY
                            5: 14800000000,  # BATTERY_PROPERTY_ENERGY_COUNTER
                            6: 3,            # BATTERY_STATUS_DISCHARGING
                        }
                        val = prop_map.get(prop_id, 78)
                    elif mname in ("getTotalBytes", "getTotalSpace", "getBlockCountLong"):
                        val = self._profile_meta["total_blocks"] * 4096 if "BlockCount" not in mname else self._profile_meta["total_blocks"]
                    elif mname in ("getAvailableBytes", "getFreeBytes", "getUsableSpace", "getFreeSpace", "getAvailableBlocksLong", "getFreeBlocksLong"):
                        val = self._profile_meta["free_blocks"] * 4096 if "Blocks" not in mname else self._profile_meta["free_blocks"]
                    elif mname == "getBlockSizeLong":
                        val = 4096
                    elif mname == "length":
                        val = self._profile_meta["apk_size"]
                    elif mname == "lastModified":
                        val = self._profile_meta["install_ts_ms"]
                    else:
                        val = 38338

                    if len(self.jni_call_trace["CallLongMethod"]) < 60:
                        self.jni_call_trace["CallLongMethod"].append(f"{cname}.{mname}={val}")
                    ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF
                return _hook

            for idx, var in ((52, "dot"), (53, "V"), (54, "A")):
                self.ql.mem.write_ptr(
                    self.env_vtable + (idx * 8),
                    self._make_trampoline(f"CallLong_v9_{var}", make_call_long_hook(var)),
                )

            # ------------------------------------------------------------------
            # 5. VÁ CallStaticLongMethod (JNI idx 132..134)
            #    Sửa Tag 145 (`SystemClock.elapsedRealtime` & `uptimeMillis` = boot-relative)
            # ------------------------------------------------------------------
            def hook_call_static_long_v9(ql):
                minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                cname, mname, _ = minfo
                uptime_sec = 184320
                if mname == "wvvvuuuv":
                    val = 0
                elif mname == "elapsedRealtime":
                    val = uptime_sec * 1000 + 125
                elif mname == "uptimeMillis":
                    val = (uptime_sec - 1800) * 1000 + 120
                elif mname in ("elapsedRealtimeNanos", "nanoTime"):
                    val = uptime_sec * 1_000_000_000
                elif mname == "currentTimeMillis":
                    val = int(time.time() * 1000)
                else:
                    val = uptime_sec * 1000

                if len(self.jni_call_trace["CallStaticLongMethod"]) < 50:
                    self.jni_call_trace["CallStaticLongMethod"].append(f"{cname}.{mname}={val}")
                ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF

            t_csl = self._make_trampoline("CallStaticLong_v9", hook_call_static_long_v9)
            for idx in (132, 133, 134):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_csl)

            # ------------------------------------------------------------------
            # 6. VÁ CallStaticIntMethod (JNI idx 129=dot, 130=V, 131=A)
            #    (`Settings$System/Global/Secure.getInt`, `Process.myUid`, `Process.myPid`)
            # ------------------------------------------------------------------
            def make_call_static_int_hook(variant: str):
                def _hook(ql):
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    cname, mname, _ = minfo
                    val = 0
                    if mname == "getInt":
                        arg0 = self._get_jni_arg(ql, variant, 0)
                        arg1 = self._get_jni_arg(ql, variant, 1)
                        key_str = ""
                        if arg1 in self.jni_strings:
                            key_str = self.jni_strings[arg1]["text"]
                        elif arg0 in self.jni_strings:
                            key_str = self.jni_strings[arg0]["text"]
                        settings_int_map = {
                            "adb_enabled": 0,
                            "development_settings_enabled": 0,
                            "mock_location": 0,
                            "install_non_market_apps": 0,
                            "screen_brightness": 128,
                            "screen_brightness_mode": 1,
                            "screen_off_timeout": 60000,
                            "auto_time": 1,
                            "auto_time_zone": 1,
                            "airplane_mode_on": 0,
                            "usb_mass_storage_enabled": 1,
                            "accelerometer_rotation": 1,
                            "haptic_feedback_enabled": 1,
                            "sound_effects_enabled": 1,
                            "navigation_mode": 2,
                            "boot_count": 14,
                        }
                        val = settings_int_map.get(key_str, 0)
                        if len(self.jni_call_trace["CallStaticIntMethod"]) < 60:
                            self.jni_call_trace["CallStaticIntMethod"].append(f"{cname}.getInt({key_str})={val}")
                    elif mname == "myUid":
                        val = self._profile_meta["app_uid"]
                    elif mname in ("myPid", "myTid"):
                        val = self._profile_meta["session_pid"]
                    else:
                        if len(self.jni_call_trace["CallStaticIntMethod"]) < 60:
                            self.jni_call_trace["CallStaticIntMethod"].append(f"{cname}.{mname}={val}")
                    ql.arch.regs.x0 = val & 0xFFFFFFFF
                return _hook

            for idx, var in ((129, "dot"), (130, "V"), (131, "A")):
                self.ql.mem.write_ptr(
                    self.env_vtable + (idx * 8),
                    self._make_trampoline(f"CallStaticInt_v9_{var}", make_call_static_int_hook(var)),
                )

            # ------------------------------------------------------------------
            # 7. VÁ GetStaticIntField (JNI idx 150) -> SDK_INT = 34, giữ mặc định 1 cho hằng số khác
            # ------------------------------------------------------------------
            def hook_get_static_int_field_v9(ql):
                fid = ql.arch.regs.x2
                cname, fname, _ = _get_field_info(fid)
                if fname == "wvvvuuwu":
                    val = 493
                elif fname == "wvvvvuuw":
                    val = 11
                elif fname in ("SDK_INT", "sdk_int"):
                    val = 34
                elif fname == "PREVIEW_SDK_INT":
                    val = 0
                else:
                    val = 1
                if len(self.jni_call_trace["GetStaticIntField"]) < 60:
                    self.jni_call_trace["GetStaticIntField"].append(f"{cname}.{fname}={val}")
                ql.arch.regs.x0 = val

            self.ql.mem.write_ptr(
                self.env_vtable + (150 * 8),
                self._make_trampoline("GetStaticIntField_v9", hook_get_static_int_field_v9),
            )

            # ------------------------------------------------------------------
            # 8. VÁ CallBooleanMethod (37..39) & CallStaticBooleanMethod (117..119)
            #    Sửa Tag 221 ("0,0,0,0,0,0,0") & khôi phục High-Tags
            # ------------------------------------------------------------------
            s22_supported_features = {
                "android.hardware.bluetooth",
                "android.hardware.bluetooth_le",
                "android.hardware.camera",
                "android.hardware.camera.any",
                "android.hardware.camera.autofocus",
                "android.hardware.camera.flash",
                "android.hardware.camera.front",
                "android.hardware.faketouch",
                "android.hardware.fingerprint",
                "android.hardware.location",
                "android.hardware.location.gps",
                "android.hardware.location.network",
                "android.hardware.microphone",
                "android.hardware.nfc",
                "android.hardware.screen.landscape",
                "android.hardware.screen.portrait",
                "android.hardware.sensor.accelerometer",
                "android.hardware.sensor.barometer",
                "android.hardware.sensor.compass",
                "android.hardware.sensor.gyroscope",
                "android.hardware.sensor.light",
                "android.hardware.sensor.proximity",
                "android.hardware.sensor.stepcounter",
                "android.hardware.sensor.stepdetector",
                "android.hardware.telephony",
                "android.hardware.telephony.gsm",
                "android.hardware.touchscreen",
                "android.hardware.touchscreen.multitouch",
                "android.hardware.touchscreen.multitouch.distinct",
                "android.hardware.touchscreen.multitouch.jazzhand",
                "android.hardware.usb.accessory",
                "android.hardware.usb.host",
                "android.hardware.wifi",
                "android.hardware.wifi.direct",
            }

            def make_call_bool_hook(variant: str):
                def _hook(ql):
                    x1 = ql.arch.regs.x1
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    cname, mname, _ = minfo
                    arg0 = self._get_jni_arg(ql, variant, 0)
                    detail = mname
                    res = 0
                    if mname == "hasSystemFeature":
                        feat = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        detail = f"hasSystemFeature({feat})"
                        res = 1 if (feat and feat in s22_supported_features) else 0
                    elif mname == "booleanValue":
                        res = 1 if self.boolean_objects.get(x1, False) else 0
                    elif mname in (
                        "commit",
                        "apply",
                        "hasVibrator",
                        "isKeyguardSecure",
                        "isDeviceSecure",
                        "isHardwareDetected",
                        "hasEnrolledFingerprints",
                        "isInteractive",
                        "isWifiEnabled",
                        "isConnectedOrConnecting",
                        "isProviderEnabled",
                        "isEnabled",
                        "isScreenHdr",
                        "isScreenWideColorGamut",
                        "isConnected",
                        "isAvailable",
                        "exists",
                        "canRead",
                        "isUp",
                        "isCleartextTrafficPermitted",
                    ):
                        res = 1
                    else:
                        res = 0

                    if len(self.jni_call_trace["CallBooleanMethod"]) < 80:
                        self.jni_call_trace["CallBooleanMethod"].append(f"{cname}.{detail}={res}")
                    ql.arch.regs.x0 = res
                return _hook

            for idx, var in ((37, "dot"), (38, "V"), (39, "A")):
                self.ql.mem.write_ptr(
                    self.env_vtable + (idx * 8),
                    self._make_trampoline(f"CallBool_v9_{var}", make_call_bool_hook(var)),
                )

            t_csb = self._make_trampoline("CallStaticBool_v9", lambda ql: setattr(ql.arch.regs, "x0", 0))
            for idx in (117, 118, 119):
                self.ql.mem.write_ptr(self.env_vtable + (idx * 8), t_csb)

            # ------------------------------------------------------------------
            # 9. VÁ GetArrayLength (171) & GetObjectArrayElement (173) cho SUPPORTED_ABIS (0x888800E0)
            # ------------------------------------------------------------------
            supported_abis = ["arm64-v8a", "armeabi-v7a", "armeabi"]

            def hook_get_array_length_v9(ql):
                handle = ql.arch.regs.x1
                if handle == 0x888800EF:
                    ql.arch.regs.x0 = 7
                    return
                if handle == 0x888800E0:
                    ql.arch.regs.x0 = len(supported_abis)
                    return
                if handle in self.list_objects:
                    ql.arch.regs.x0 = len(self.list_objects[handle])
                    return
                ql.arch.regs.x0 = len(self.jni_byte_arrays[handle]["data"]) if handle in self.jni_byte_arrays else 0

            def hook_get_object_array_element_v9(ql):
                arr_h = ql.arch.regs.x1
                elem_idx = int(ql.arch.regs.x2)
                if arr_h == 0x888800EF and 0 <= elem_idx < 7:
                    ql.arch.regs.x0 = 0x888800F0 + elem_idx
                    return
                if arr_h == 0x888800E0 and 0 <= elem_idx < len(supported_abis):
                    ql.arch.regs.x0 = self._make_jni_string(supported_abis[elem_idx])
                    return
                if arr_h in self.list_objects and 0 <= elem_idx < len(self.list_objects[arr_h]):
                    ql.arch.regs.x0 = self._make_jni_string(str(self.list_objects[arr_h][elem_idx]))
                    return
                ql.arch.regs.x0 = 0

            self.ql.mem.write_ptr(
                self.env_vtable + (171 * 8),
                self._make_trampoline("GetArrayLength_v9", hook_get_array_length_v9),
            )
            self.ql.mem.write_ptr(
                self.env_vtable + (173 * 8),
                self._make_trampoline("GetObjArrayElem_v9", hook_get_object_array_element_v9),
            )

        def _setup_libc_mocks(self):
            super()._setup_libc_mocks()

            # ------------------------------------------------------------------
            # 1. VÁ mock_uname: 65-byte stride per field (__NEW_UTS_LEN + 1)
            #    Sửa Tag 230 = "aarch64" & Tag 253 = "#1 SMP PREEMPT..."
            # ------------------------------------------------------------------
            def mock_uname_v9(ql):
                buf_ptr = ql.arch.regs.x0
                self.jni_call_trace["uname_called"] += 1
                if buf_ptr > 0x1000:
                    fields = [
                        b"Linux",
                        b"localhost",
                        b"5.10.198-android12-9-28575149-abS908EXXS7DXB1",
                        b"#1 SMP PREEMPT Tue Feb 20 18:32:10 KST 2024",
                        b"aarch64",
                        b"(none)",
                    ]
                    out = bytearray(65 * len(fields))
                    for i, f in enumerate(fields):
                        raw = f[:64] + b"\x00"
                        out[i * 65 : i * 65 + len(raw)] = raw
                    ql.mem.write(buf_ptr, bytes(out))
                ql.arch.regs.x0 = 0

            # ------------------------------------------------------------------
            # 2. VÁ mock_clock_gettime: tách biệt CLOCK_REALTIME (0) vs MONOTONIC (1) / BOOTTIME (7)
            #    Sửa Tag 145
            # ------------------------------------------------------------------
            def mock_clock_gettime_v9(ql):
                clk_id = int(ql.arch.regs.x0) & 0xFFFFFFFF
                tp_ptr = ql.arch.regs.x1
                if tp_ptr > 0x1000:
                    uptime_sec = 184320.125
                    if clk_id in (0, 5):      # CLOCK_REALTIME
                        now = time.time()
                    elif clk_id == 7:         # CLOCK_BOOTTIME
                        now = uptime_sec
                    elif clk_id in (1, 4, 6): # CLOCK_MONOTONIC
                        now = uptime_sec - 1800.0
                    else:
                        now = 1.250
                    sec = int(now)
                    nsec = int((now - sec) * 1_000_000_000)
                    ql.mem.write(tp_ptr, struct.pack("<qq", sec, nsec))
                ql.arch.regs.x0 = 0

            # ------------------------------------------------------------------
            # 3. VÁ mock_localtime_r: tính chuẩn tm_wday (Sun=0..Sat=6) & tm_yday
            # ------------------------------------------------------------------
            def mock_localtime_r_v9(ql):
                timep, tm_ptr = ql.arch.regs.x0, ql.arch.regs.x1
                try:
                    ts = struct.unpack("<q", bytes(ql.mem.read(timep, 8)))[0] if timep > 0x1000 else int(time.time())
                    tz_vn = datetime.timezone(datetime.timedelta(hours=7))
                    dt = datetime.datetime.fromtimestamp(ts, tz_vn)
                except Exception:
                    dt = datetime.datetime.now()
                if tm_ptr > 0x1000:
                    tm_wday = (dt.weekday() + 1) % 7
                    tm_yday = dt.timetuple().tm_yday - 1
                    tm_bytes = struct.pack(
                        "<9iqq",
                        dt.second, dt.minute, dt.hour, dt.day, dt.month - 1,
                        dt.year - 1900, tm_wday, tm_yday, 0,
                        7 * 3600, 0,
                    )
                    ql.mem.write(tm_ptr, tm_bytes)
                ql.arch.regs.x0 = tm_ptr

            # ------------------------------------------------------------------
            # 4. VÁ opendir / readdir / readdir64 / closedir / dirfd
            #    Sửa Tag 212 ("proc": "0:22") & Tag 8 ("0")
            # ------------------------------------------------------------------
            def _get_dir_entries(norm: str) -> list:
                if norm == "/proc":
                    return [
                        (".", 4), ("..", 4), ("self", 10), ("net", 4),
                        ("version", 8), ("cpuinfo", 8), ("meminfo", 8),
                        ("stat", 8), ("uptime", 8), ("mounts", 10),
                        ("filesystems", 8), ("cmdline", 8),
                    ]
                if norm in ("/proc/self", "/proc/self/fd"):
                    return [(".", 4), ("..", 4), ("status", 8), ("maps", 8), ("mountinfo", 8), ("cmdline", 8)]
                if norm == "/sys":
                    return [(".", 4), ("..", 4), ("class", 4), ("devices", 4), ("bus", 4)]
                return [(".", 4), ("..", 4)]

            def mock_opendir_v9(ql):
                path = self._read_c_string(ql.arch.regs.x0, max_len=1024) if ql.arch.regs.x0 else ""
                norm = self._normalize_vfs_path(path).rstrip("/") or "/"
                self.jni_call_trace["opendir_called"].append(norm)
                is_valid_dir = (
                    norm in self.vfs_dirs
                    or norm in ("/proc", "/sys", "/dev", "/data", "/system", "/vendor", "/storage")
                    or any(k.startswith(norm + "/") for k in self.vfs_files)
                )
                if not is_valid_dir or self._is_blacklisted_path(norm):
                    ql.arch.regs.x0 = 0
                    return
                self.fd_counter += 1
                fd = self.fd_counter
                self.open_fds[fd] = {"path": norm, "data": b"", "pos": 0, "is_dir": True}
                dir_ptr = self.curr_heap
                self.curr_heap += 0x200
                self.open_dirs[dir_ptr] = {
                    "path": norm,
                    "entries": _get_dir_entries(norm),
                    "idx": 0,
                    "fd": fd,
                    "dirent_buf": dir_ptr + 0x20,
                }
                # Ghi fd vào đầu struct DIR (Bionic DIR.__fd_ nằm ở offset 0)
                ql.mem.write(dir_ptr, struct.pack("<i", fd))
                ql.arch.regs.x0 = dir_ptr

            def mock_dirfd_v9(ql):
                dir_ptr = ql.arch.regs.x0
                dinfo = self.open_dirs.get(dir_ptr)
                if dinfo:
                    ql.arch.regs.x0 = dinfo["fd"]
                elif dir_ptr > 0x1000:
                    try:
                        ql.arch.regs.x0 = struct.unpack("<i", bytes(ql.mem.read(dir_ptr, 4)))[0]
                    except Exception:
                        ql.arch.regs.x0 = (-22) & 0xFFFFFFFFFFFFFFFF
                else:
                    ql.arch.regs.x0 = (-22) & 0xFFFFFFFFFFFFFFFF

            def mock_readdir_v9(ql):
                dir_ptr = ql.arch.regs.x0
                dinfo = self.open_dirs.get(dir_ptr)
                if not dinfo or dinfo["idx"] >= len(dinfo["entries"]):
                    ql.arch.regs.x0 = 0
                    return
                name, dtype = dinfo["entries"][dinfo["idx"]]
                dinfo["idx"] += 1
                dirent_ptr = dinfo["dirent_buf"]
                name_b = name.encode("utf-8")[:255] + b"\x00"
                d_ino = (int(hashlib.sha256((dinfo["path"] + "/" + name).encode()).hexdigest()[:8], 16) & 0x7FFFFFFF) or 100
                d_reclen = 24 + ((len(name_b) + 7) & ~7)
                hdr = struct.pack("<QqHB", d_ino, dinfo["idx"], d_reclen, dtype)
                buf = bytearray(d_reclen)
                buf[:len(hdr)] = hdr
                buf[19 : 19 + len(name_b)] = name_b
                ql.mem.write(dirent_ptr, bytes(buf))
                ql.arch.regs.x0 = dirent_ptr

            def mock_closedir_v9(ql):
                dir_ptr = ql.arch.regs.x0
                dinfo = self.open_dirs.pop(dir_ptr, None)
                if dinfo and dinfo["fd"] in self.open_fds:
                    del self.open_fds[dinfo["fd"]]
                ql.arch.regs.x0 = 0

            # ------------------------------------------------------------------
            # 5. VÁ open / openat / fstat / fstatat / statx / syscall(56, 79, 80, 113, 160, 291)
            # ------------------------------------------------------------------
            orig_openat = self.libc_mocks["openat"]

            def mock_openat_v9(ql):
                dirfd = int(ql.arch.regs.x0)
                path = self._read_c_string(ql.arch.regs.x1, max_len=1024)
                full_path = self._resolve_dirfd_path(dirfd, path, 0)
                norm = full_path.rstrip("/") or "/"
                if norm in self.vfs_dirs or norm in ("/proc", "/sys", "/dev", "/data", "/system", "/vendor", "/storage"):
                    self.fd_counter += 1
                    fd = self.fd_counter
                    self.open_fds[fd] = {"path": norm, "data": b"", "pos": 0, "is_dir": True}
                    ql.arch.regs.x0 = fd
                    return
                return orig_openat(ql)

            def mock_fstat_v9(ql):
                fd = int(ql.arch.regs.x0)
                stat_buf = ql.arch.regs.x1
                info = self.open_fds.get(fd)
                path = info["path"] if info else "/proc"
                fsize = len(info["data"]) if (info and not info.get("is_urandom") and not info.get("is_dir")) else None
                if stat_buf > 0x1000:
                    self._write_path_stat_buf(stat_buf, path, fsize)
                ql.arch.regs.x0 = 0

            def mock_fstatat_v9(ql):
                dirfd = int(ql.arch.regs.x0)
                rel_path = self._read_c_string(ql.arch.regs.x1, max_len=1024) if ql.arch.regs.x1 else ""
                stat_buf = ql.arch.regs.x2
                flags = int(ql.arch.regs.x3) & 0xFFFFFFFF
                full_path = self._resolve_dirfd_path(dirfd, rel_path, flags)
                if len(self.jni_call_trace["fstatat_called"]) < 50:
                    self.jni_call_trace["fstatat_called"].append(
                        f"dirfd={dirfd},rel='{rel_path}',flags=0x{flags:x}->'{full_path}'"
                    )
                if full_path and self._is_blacklisted_path(full_path):
                    ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF
                    return
                if stat_buf > 0x1000:
                    vdata = self.vfs_files.get(full_path)
                    self._write_path_stat_buf(stat_buf, full_path or "/proc", len(vdata) if vdata is not None else None)
                ql.arch.regs.x0 = 0

            def mock_statx_v9(ql):
                dirfd = int(ql.arch.regs.x0)
                rel_path = self._read_c_string(ql.arch.regs.x1, max_len=1024) if ql.arch.regs.x1 else ""
                flags = int(ql.arch.regs.x2) & 0xFFFFFFFF
                buf_ptr = ql.arch.regs.x4
                full_path = self._resolve_dirfd_path(dirfd, rel_path, flags)
                if len(self.jni_call_trace["statx_called"]) < 50:
                    self.jni_call_trace["statx_called"].append(
                        f"dirfd={dirfd},rel='{rel_path}',flags=0x{flags:x}->'{full_path}'"
                    )
                if full_path and self._is_blacklisted_path(full_path):
                    ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF
                    return
                if buf_ptr > 0x1000:
                    self._write_path_statx_buf(buf_ptr, full_path or "/proc")
                ql.arch.regs.x0 = 0

            orig_syscall = self.libc_mocks["syscall"]

            def mock_syscall_v9(ql):
                sysno = int(ql.arch.regs.x0)
                a0 = ql.arch.regs.x1
                a1 = ql.arch.regs.x2
                a2 = ql.arch.regs.x3
                a3 = ql.arch.regs.x4
                a4 = ql.arch.regs.x5
                if sysno == 56:  # __NR_openat(dirfd=a0, path=a1, flags=a2, mode=a3)
                    rel_path = self._read_c_string(a1, max_len=1024) if a1 else ""
                    full_path = self._resolve_dirfd_path(int(a0), rel_path, 0)
                    norm = full_path.rstrip("/") or "/"
                    if norm in self.vfs_dirs or norm in ("/proc", "/sys", "/dev", "/data", "/system", "/vendor", "/storage"):
                        self.fd_counter += 1
                        fd = self.fd_counter
                        self.open_fds[fd] = {"path": norm, "data": b"", "pos": 0, "is_dir": True}
                        ql.arch.regs.x0 = fd
                        return
                elif sysno == 79:  # __NR_newfstatat(dirfd=a0, path=a1, buf=a2, flags=a3)
                    rel_path = self._read_c_string(a1, max_len=1024) if a1 else ""
                    full_path = self._resolve_dirfd_path(int(a0), rel_path, int(a3) & 0xFFFFFFFF)
                    if len(self.jni_call_trace["fstatat_called"]) < 50:
                        self.jni_call_trace["fstatat_called"].append(
                            f"sys79:dirfd={a0},rel='{rel_path}',flags=0x{int(a3)&0xFFFFFFFF:x}->'{full_path}'"
                        )
                    if full_path and self._is_blacklisted_path(full_path):
                        ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF
                        return
                    if a2 > 0x1000:
                        vdata = self.vfs_files.get(full_path)
                        self._write_path_stat_buf(a2, full_path or "/proc", len(vdata) if vdata is not None else None)
                    ql.arch.regs.x0 = 0
                    return
                elif sysno == 80:  # __NR_fstat(fd=a0, buf=a1)
                    fd = int(a0)
                    info = self.open_fds.get(fd)
                    path = info["path"] if info else "/proc"
                    fsize = len(info["data"]) if (info and not info.get("is_urandom") and not info.get("is_dir")) else None
                    if a1 > 0x1000:
                        self._write_path_stat_buf(a1, path, fsize)
                    ql.arch.regs.x0 = 0
                    return
                elif sysno == 113:  # __NR_clock_gettime(clk_id=a0, tp=a1)
                    ql.arch.regs.x0 = a0
                    ql.arch.regs.x1 = a1
                    mock_clock_gettime_v9(ql)
                    return
                elif sysno == 160:  # __NR_uname(buf=a0)
                    ql.arch.regs.x0 = a0
                    mock_uname_v9(ql)
                    return
                elif sysno == 291:  # __NR_statx(dirfd=a0, path=a1, flags=a2, mask=a3, buf=a4)
                    rel_path = self._read_c_string(a1, max_len=1024) if a1 else ""
                    full_path = self._resolve_dirfd_path(int(a0), rel_path, int(a2) & 0xFFFFFFFF)
                    if len(self.jni_call_trace["statx_called"]) < 50:
                        self.jni_call_trace["statx_called"].append(
                            f"sys291:dirfd={a0},rel='{rel_path}',flags=0x{int(a2)&0xFFFFFFFF:x}->'{full_path}'"
                        )
                    if full_path and self._is_blacklisted_path(full_path):
                        ql.arch.regs.x0 = (-1) & 0xFFFFFFFFFFFFFFFF
                        return
                    if a4 > 0x1000:
                        self._write_path_statx_buf(a4, full_path or "/proc")
                    ql.arch.regs.x0 = 0
                    return
                orig_syscall(ql)

            self.libc_mocks.update({
                "uname": mock_uname_v9,
                "clock_gettime": mock_clock_gettime_v9,
                "localtime_r": mock_localtime_r_v9,
                "opendir": mock_opendir_v9,
                "fdopendir": mock_opendir_v9,
                "dirfd": mock_dirfd_v9,
                "readdir": mock_readdir_v9,
                "readdir64": mock_readdir_v9,
                "closedir": mock_closedir_v9,
                "openat": mock_openat_v9,
                "__openat_2": mock_openat_v9,
                "fstat": mock_fstat_v9,
                "fstat64": mock_fstat_v9,
                "fstatat": mock_fstatat_v9,
                "fstatat64": mock_fstatat_v9,
                "newfstatat": mock_fstatat_v9,
                "statx": mock_statx_v9,
                "syscall": mock_syscall_v9,
            })


    return Exp9UnifiedLiveSigner
