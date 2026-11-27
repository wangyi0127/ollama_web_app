import gzip
import io
import struct
import tarfile
import unittest
import zipfile

from ollama_web_app.attachments import extract_attachment_text


def _ethernet_udp_packet():
    source = bytes((192, 0, 2, 1))
    destination = bytes((198, 51, 100, 2))
    udp = struct.pack("!HHHH", 5353, 53, 8, 0)
    ipv4 = struct.pack(
        "!BBHHHBBH4s4s",
        0x45, 0, 20 + len(udp), 1, 0, 64, 17, 0, source, destination,
    )
    return b"\x00" * 12 + b"\x08\x00" + ipv4 + udp


def _pcap():
    packet = _ethernet_udp_packet()
    return (
        b"\xd4\xc3\xb2\xa1"
        + struct.pack("<HHIIII", 2, 4, 0, 0, 65535, 1)
        + struct.pack("<IIII", 1700000000, 500000, len(packet), len(packet))
        + packet
    )


def _pcapng_block(block_type, body):
    length = len(body) + 12
    return struct.pack("<II", block_type, length) + body + struct.pack("<I", length)


def _pcapng():
    section = (
        b"\x0a\x0d\x0d\x0a"
        + struct.pack("<I", 28)
        + b"\x4d\x3c\x2b\x1a"
        + struct.pack("<HHq", 1, 0, -1)
        + struct.pack("<I", 28)
    )
    interface = _pcapng_block(1, struct.pack("<HHI", 1, 0, 65535))
    packet = _ethernet_udp_packet()
    padded_packet = packet + b"\x00" * ((-len(packet)) % 4)
    enhanced_packet = _pcapng_block(
        6,
        struct.pack("<IIIII", 0, 0, 1_000_000, len(packet), len(packet))
        + padded_packet,
    )
    return section + interface + enhanced_packet


def _pe_executable():
    data = bytearray(96)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 68, 0x8664)
    data[72:] = b"sample executable strings"
    return bytes(data)


class AttachmentTests(unittest.TestCase):
    def test_extracts_system_log_and_compressed_log(self):
        log = b"Nov 27 12:00:00 host service: started\n"
        self.assertIn("service: started", extract_attachment_text("system.log", log))
        self.assertIn(
            "service: started",
            extract_attachment_text("system.log.gz", gzip.compress(log)),
        )

    def test_extracts_logs_and_capture_from_zip(self):
        archive_data = io.BytesIO()
        with zipfile.ZipFile(archive_data, "w") as archive:
            archive.writestr("logs/kernel.log", "kernel: ready")
            archive.writestr("captures/sample.pcap", _pcap())

        result = extract_attachment_text("diagnostics.zip", archive_data.getvalue())
        self.assertIn("kernel: ready", result)
        self.assertIn("UDP 192.0.2.1:5353 -> 198.51.100.2:53", result)

    def test_extracts_pcap_and_pcapng_packet_summaries(self):
        pcap_text = extract_attachment_text("capture.pcap", _pcap())
        pcapng_text = extract_attachment_text("capture.pcapng", _pcapng())
        self.assertIn("1700000000.500000000", pcap_text)
        self.assertIn("UDP 192.0.2.1:5353 -> 198.51.100.2:53", pcap_text)
        self.assertIn("1.000000000", pcapng_text)
        self.assertIn("UDP 192.0.2.1:5353 -> 198.51.100.2:53", pcapng_text)

    def test_extracts_tar_gz_log(self):
        archive_data = io.BytesIO()
        content = b"kernel: boot complete"
        with tarfile.open(fileobj=archive_data, mode="w:gz") as archive:
            member = tarfile.TarInfo("var/log/boot.log")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))

        result = extract_attachment_text("logs.tar.gz", archive_data.getvalue())
        self.assertIn("kernel: boot complete", result)

    def test_rejects_malformed_capture(self):
        with self.assertRaisesRegex(ValueError, "PCAP 文件头不完整"):
            extract_attachment_text("broken.pcap", b"not a capture")

    def test_reads_source_code_as_text(self):
        source = b"print('hello from Python')\n"
        self.assertEqual(extract_attachment_text("example.py", source), source.decode())

    def test_summarizes_executable_without_running_it(self):
        result = extract_attachment_text("program.exe", _pe_executable())
        self.assertIn("Windows PE 可执行文件（x86-64）", result)
        self.assertIn("sample executable strings", result)
        self.assertIn("未被执行", result)

    def test_lists_android_package_entries_without_extracting_them(self):
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("AndroidManifest.xml", b"manifest")
            archive.writestr("classes.dex", b"dex")

        result = extract_attachment_text("application.apk", package.getvalue())
        self.assertIn("ZIP 格式程序包", result)
        self.assertIn("AndroidManifest.xml", result)
        self.assertIn("classes.dex", result)


if __name__ == "__main__":
    unittest.main()
