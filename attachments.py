import bz2
import gzip
import lzma
import re
import struct
import tarfile
import zipfile
from io import BytesIO
from mimetypes import guess_type
from xml.etree import ElementTree

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .config import MAX_OFFICE_ARCHIVE_BYTES, MAX_OFFICE_XML_BYTES

MAX_CAPTURE_PACKETS = 2000
MAX_CAPTURE_PACKET_BYTES = 1_000_000
TEXT_ARCHIVE_EXTENSIONS = {
    ".txt", ".log", ".syslog", ".out", ".err", ".dmesg", ".csv", ".json",
    ".xml", ".yaml", ".yml", ".ini", ".conf", ".cfg", ".md",
}
CAPTURE_EXTENSIONS = {".pcap", ".pcapng", ".cap"}
EXECUTABLE_EXTENSIONS = {
    ".exe", ".dll", ".sys", ".scr", ".com", ".msi", ".msix", ".appx",
    ".appxbundle", ".msixbundle", ".elf", ".so", ".appimage", ".run",
    ".bin", ".dylib", ".dmg", ".pkg", ".apk", ".aab", ".ipa", ".dex",
    ".odex", ".oat", ".jar", ".class", ".wasm", ".deb", ".rpm", ".snap",
    ".flatpak",
}
EXECUTABLE_ARCHIVE_EXTENSIONS = {".apk", ".aab", ".ipa", ".jar"}
MAX_BINARY_STRINGS = 100


def attachment_mime_type(filename):
    return guess_type(filename)[0] or "application/octet-stream"


def _read_office_xml(archive, member_name):
    info = archive.getinfo(member_name)
    if info.file_size > MAX_OFFICE_XML_BYTES:
        raise ValueError(f"Office 文档内部文件过大：{member_name}")
    return ElementTree.fromstring(archive.read(member_name))


def _extract_office_text(filename, data):
    with zipfile.ZipFile(BytesIO(data)) as archive:
        if sum(info.file_size for info in archive.infolist()) > MAX_OFFICE_ARCHIVE_BYTES:
            raise ValueError("Office 文档解压后的内容过大。")

        if filename.lower().endswith(".docx"):
            root = _read_office_xml(archive, "word/document.xml")
            return "\n".join(
                node.text or ""
                for node in root.iter()
                if node.tag.rsplit("}", 1)[-1] == "t"
            )

        if filename.lower().endswith(".pptx"):
            slide_names = sorted(
                name
                for name in archive.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
            )
            parts = []
            for slide_name in slide_names:
                root = _read_office_xml(archive, slide_name)
                parts.append(
                    "\n".join(
                        node.text or ""
                        for node in root.iter()
                        if node.tag.rsplit("}", 1)[-1] == "t"
                    )
                )
            return "\n".join(parts)

        if filename.lower().endswith(".xlsx"):
            shared_strings = []
            if "xl/sharedStrings.xml" in archive.namelist():
                root = _read_office_xml(archive, "xl/sharedStrings.xml")
                shared_strings = [
                    "".join(
                        node.text or ""
                        for node in item.iter()
                        if node.tag.rsplit("}", 1)[-1] == "t"
                    )
                    for item in root
                ]

            sheet_names = sorted(
                name
                for name in archive.namelist()
                if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)
            )
            rows = []
            for sheet_name in sheet_names:
                root = _read_office_xml(archive, sheet_name)
                for row in root.iter():
                    if row.tag.rsplit("}", 1)[-1] != "row":
                        continue
                    values = []
                    for cell in row:
                        if cell.tag.rsplit("}", 1)[-1] != "c":
                            continue
                        cell_type = cell.attrib.get("t")
                        value = next(
                            (
                                child.text or ""
                                for child in cell
                                if child.tag.rsplit("}", 1)[-1] == "v"
                            ),
                            "",
                        )
                        if cell_type == "s" and value:
                            try:
                                value = shared_strings[int(value)]
                            except (IndexError, ValueError) as exc:
                                raise ValueError(
                                    "XLSX 文档包含无效的共享字符串索引。"
                                ) from exc
                        elif cell_type == "inlineStr":
                            value = "".join(
                                node.text or ""
                                for node in cell.iter()
                                if node.tag.rsplit("}", 1)[-1] == "t"
                            )
                        values.append(value)
                    if values:
                        rows.append("\t".join(values))
            return "\n".join(rows)

    raise ValueError("不支持的 Office 文档格式。")


def _packet_description(packet, link_type):
    offset = 0
    if link_type == 1:
        if len(packet) < 14:
            return "截断的 Ethernet 帧"
        protocol = struct.unpack_from("!H", packet, 12)[0]
        offset = 14
        while protocol in (0x8100, 0x88A8, 0x9100):
            if len(packet) < offset + 4:
                return "截断的 VLAN 帧"
            protocol = struct.unpack_from("!H", packet, offset + 2)[0]
            offset += 4
        if protocol == 0x0800:
            network = "ipv4"
        elif protocol == 0x86DD:
            network = "ipv6"
        else:
            return f"EtherType 0x{protocol:04x}"
    elif link_type in (101, 228, 229):
        if not packet:
            return "空 IP 数据包"
        network = "ipv4" if packet[0] >> 4 == 4 else "ipv6" if packet[0] >> 4 == 6 else ""
        if not network:
            return "未知网络层"
    else:
        return f"链路类型 {link_type}"

    if network == "ipv4":
        if len(packet) < offset + 20:
            return "截断的 IPv4 数据包"
        header_length = (packet[offset] & 0x0F) * 4
        if header_length < 20 or len(packet) < offset + header_length:
            return "无效的 IPv4 首部"
        source = ".".join(str(value) for value in packet[offset + 12:offset + 16])
        destination = ".".join(str(value) for value in packet[offset + 16:offset + 20])
        protocol = packet[offset + 9]
        offset += header_length
    else:
        if len(packet) < offset + 40:
            return "截断的 IPv6 数据包"
        source = ":".join(
            f"{int.from_bytes(packet[index:index + 2], 'big'):x}"
            for index in range(offset + 8, offset + 24, 2)
        )
        destination = ":".join(
            f"{int.from_bytes(packet[index:index + 2], 'big'):x}"
            for index in range(offset + 24, offset + 40, 2)
        )
        protocol = packet[offset + 6]
        offset += 40
        extension_headers = {0, 43, 44, 51, 60}
        while protocol in extension_headers and len(packet) >= offset + 2:
            next_protocol = packet[offset]
            extension_length = (
                (packet[offset + 1] + 2) * 4
                if protocol == 51
                else (packet[offset + 1] + 1) * 8
            )
            if len(packet) < offset + extension_length:
                return "截断的 IPv6 扩展首部"
            offset += extension_length
            protocol = next_protocol

    protocol_name = {1: "ICMP", 6: "TCP", 17: "UDP", 58: "ICMPv6"}.get(
        protocol, f"IP 协议 {protocol}"
    )
    if protocol in (6, 17) and len(packet) >= offset + 4:
        source_port, destination_port = struct.unpack_from("!HH", packet, offset)
        return (
            f"{protocol_name} {source}:{source_port} -> "
            f"{destination}:{destination_port}"
        )
    return f"{protocol_name} {source} -> {destination}"


def _extract_pcap_text(data):
    if len(data) < 24:
        raise ValueError("PCAP 文件头不完整。")
    byte_order = {
        b"\xd4\xc3\xb2\xa1": "<",
        b"\xa1\xb2\xc3\xd4": ">",
        b"\x4d\x3c\xb2\xa1": "<",
        b"\xa1\xb2\x3c\x4d": ">",
    }.get(data[:4])
    if byte_order is None:
        raise ValueError("PCAP 文件头或字节序无效。")
    _, _, _, _, snap_length, link_type = struct.unpack_from(
        f"{byte_order}HHIIII", data, 4
    )
    if snap_length > MAX_CAPTURE_PACKET_BYTES:
        raise ValueError("PCAP 声明的单包大小超过允许上限。")
    fraction_scale = 1_000_000_000 if data[:4] in (
        b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d"
    ) else 1_000_000

    lines = ["PCAP 流量摘要："]
    offset = 24
    packet_count = 0
    while offset < len(data) and packet_count < MAX_CAPTURE_PACKETS:
        if len(data) - offset < 16:
            raise ValueError("PCAP 数据包记录头不完整。")
        seconds, fraction, captured_length, _ = struct.unpack_from(
            f"{byte_order}IIII", data, offset
        )
        offset += 16
        if captured_length > MAX_CAPTURE_PACKET_BYTES or offset + captured_length > len(data):
            raise ValueError("PCAP 数据包长度无效或数据不完整。")
        packet = data[offset:offset + captured_length]
        offset += captured_length
        if fraction >= fraction_scale:
            raise ValueError("PCAP 数据包时间戳无效。")
        timestamp = f"{seconds + fraction / fraction_scale:.9f}"
        lines.append(
            f"{packet_count + 1}. {timestamp} "
            f"{_packet_description(packet, link_type)}"
        )
        packet_count += 1
    if offset < len(data):
        lines.append(f"已截断显示：最多列出前 {MAX_CAPTURE_PACKETS} 个数据包。")
    if packet_count == 0:
        raise ValueError("PCAP 文件中没有数据包。")
    return "\n".join(lines)


def _pcapng_options(data, byte_order):
    options = {}
    offset = 0
    while offset + 4 <= len(data):
        code, length = struct.unpack_from(f"{byte_order}HH", data, offset)
        offset += 4
        if code == 0:
            break
        padded_length = (length + 3) & ~3
        if offset + padded_length > len(data):
            break
        options[code] = data[offset:offset + length]
        offset += padded_length
    return options


def _extract_pcapng_text(data):
    lines = ["PCAPNG 流量摘要："]
    interfaces = []
    offset = 0
    byte_order = None
    packet_count = 0
    while offset < len(data) and packet_count < MAX_CAPTURE_PACKETS:
        if len(data) - offset < 12:
            raise ValueError("PCAPNG 数据块不完整。")
        block_type = data[offset:offset + 4]
        if block_type == b"\x0a\x0d\x0d\x0a":
            byte_order_magic = data[offset + 8:offset + 12]
            byte_order = {
                b"\x1a\x2b\x3c\x4d": ">",
                b"\x4d\x3c\x2b\x1a": "<",
            }.get(byte_order_magic)
            if byte_order is None:
                raise ValueError("PCAPNG 字节序标记无效。")
            interfaces = []
        elif byte_order is None:
            raise ValueError("PCAPNG 缺少有效的区段头。")

        block_length = struct.unpack_from(f"{byte_order}I", data, offset + 4)[0]
        if block_length < 12 or block_length % 4 or offset + block_length > len(data):
            raise ValueError("PCAPNG 数据块长度无效或数据不完整。")
        if struct.unpack_from(f"{byte_order}I", data, offset + block_length - 4)[0] != block_length:
            raise ValueError("PCAPNG 数据块长度校验失败。")

        block_number = (
            struct.unpack_from(f"{byte_order}I", block_type)[0]
            if block_type != b"\x0a\x0d\x0d\x0a"
            else 0x0A0D0D0A
        )
        body = data[offset + 8:offset + block_length - 4]
        if block_number == 1 and len(body) >= 8:
            link_type = struct.unpack_from(f"{byte_order}H", body)[0]
            options = _pcapng_options(body[8:], byte_order)
            resolution = options.get(9, b"\x06")
            if len(resolution) == 1:
                exponent = resolution[0] & 0x7F
                base = 2 if resolution[0] & 0x80 else 10
                timestamp_scale = base ** exponent
            else:
                timestamp_scale = 1_000_000
            interfaces.append((link_type, timestamp_scale))
        elif block_number == 6 and len(body) >= 20:
            interface_id, high, low, captured_length, _ = struct.unpack_from(
                f"{byte_order}IIIII", body
            )
            if captured_length > MAX_CAPTURE_PACKET_BYTES:
                raise ValueError("PCAPNG 声明的单包大小超过允许上限。")
            packet_offset = (captured_length + 3) & ~3
            if 20 + packet_offset > len(body) or interface_id >= len(interfaces):
                raise ValueError("PCAPNG 增强数据包块无效。")
            link_type, timestamp_scale = interfaces[interface_id]
            timestamp = ((high << 32) | low) / timestamp_scale
            lines.append(
                f"{packet_count + 1}. {timestamp:.9f} "
                f"{_packet_description(body[20:20 + captured_length], link_type)}"
            )
            packet_count += 1
        elif block_number == 3 and len(body) >= 4 and interfaces:
            original_length = struct.unpack_from(f"{byte_order}I", body)[0]
            captured_length = min(original_length, len(body) - 4)
            if captured_length > MAX_CAPTURE_PACKET_BYTES:
                raise ValueError("PCAPNG 声明的单包大小超过允许上限。")
            link_type, _ = interfaces[0]
            lines.append(
                f"{packet_count + 1}. 时间未提供 "
                f"{_packet_description(body[4:4 + captured_length], link_type)}"
            )
            packet_count += 1
        offset += block_length

    if offset < len(data):
        lines.append(f"已截断显示：最多列出前 {MAX_CAPTURE_PACKETS} 个数据包。")
    if packet_count == 0:
        raise ValueError("PCAPNG 文件中没有可读取的数据包。")
    return "\n".join(lines)


def _supported_archive_member(filename):
    suffix = "." + filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    return suffix in TEXT_ARCHIVE_EXTENSIONS or suffix in CAPTURE_EXTENSIONS


def _decode_text(filename, data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"无法将 {filename} 作为 UTF-8 文本读取：{exc}") from exc
    if not text.strip():
        raise ValueError(f"{filename} 文件内容为空。")
    return text


def _binary_format(data):
    if data.startswith(b"MZ"):
        if len(data) >= 0x40:
            pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
            if pe_offset + 6 <= len(data) and data[pe_offset:pe_offset + 4] == b"PE\0\0":
                machine = struct.unpack_from("<H", data, pe_offset + 4)[0]
                architecture = {
                    0x014C: "x86",
                    0x8664: "x86-64",
                    0x01C0: "ARM",
                    0xAA64: "ARM64",
                }.get(machine, f"未知架构（0x{machine:04x}）")
                return f"Windows PE 可执行文件（{architecture}）"
        return "Windows MZ 可执行文件（PE 头不完整或无效）"

    if data.startswith(b"\x7fELF"):
        if len(data) < 20 or data[5] not in (1, 2):
            return "ELF 可执行文件（头部不完整或字节序无效）"
        byte_order = "<" if data[5] == 1 else ">"
        machine = struct.unpack_from(f"{byte_order}H", data, 18)[0]
        architecture = {
            3: "x86",
            40: "ARM",
            62: "x86-64",
            183: "ARM64",
            243: "RISC-V",
        }.get(machine, f"未知架构（{machine}）")
        bitness = {1: "32 位", 2: "64 位"}.get(data[4], "位数未知")
        return f"ELF 可执行文件（{bitness}，{architecture}）"

    mach_o_formats = {
        b"\xfe\xed\xfa\xce": ("大端", "32 位"),
        b"\xce\xfa\xed\xfe": ("小端", "32 位"),
        b"\xfe\xed\xfa\xcf": ("大端", "64 位"),
        b"\xcf\xfa\xed\xfe": ("小端", "64 位"),
    }
    if data[:4] in mach_o_formats:
        byte_order, bitness = mach_o_formats[data[:4]]
        order = ">" if byte_order == "大端" else "<"
        cpu_type = struct.unpack_from(f"{order}I", data, 4)[0] if len(data) >= 8 else 0
        architecture = {
            7: "x86",
            0x01000007: "x86-64",
            12: "ARM",
            0x0100000C: "ARM64",
        }.get(cpu_type, f"未知架构（{cpu_type}）")
        return f"Mach-O 可执行文件（{bitness}，{architecture}）"
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"):
        return "Mach-O 通用二进制文件"
    if data.startswith(b"PK\x03\x04"):
        return "ZIP 格式程序包或归档文件"
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "Windows OLE/复合文档格式"
    if data.startswith(b"#!"):
        return "脚本文件"
    return "未识别的二进制文件"


def _binary_strings(data):
    strings = []
    patterns = (
        re.compile(rb"[\x20-\x7e]{5,}"),
        re.compile(rb"(?:[\x20-\x7e]\x00){5,}"),
    )
    for pattern in patterns:
        for match in pattern.finditer(data):
            value = match.group().replace(b"\x00", b"").decode("ascii", errors="replace")
            strings.append(value[:160])
            if len(strings) >= MAX_BINARY_STRINGS:
                return strings
    return strings


def _executable_archive_entries(filename, data):
    suffix = "." + filename.lower().rsplit(".", 1)[-1]
    if suffix not in EXECUTABLE_ARCHIVE_EXTENSIONS or not zipfile.is_zipfile(BytesIO(data)):
        return []
    with zipfile.ZipFile(BytesIO(data)) as archive:
        members = archive.infolist()
        entries = [
            f"- {member.filename[:200]} ({member.file_size} 字节)"
            for member in members[:100]
            if not member.is_dir()
        ]
    if len(members) > 100:
        entries.append(f"（另有 {len(members) - 100} 个条目未列出）")
    return entries


def _extract_binary_summary(filename, data):
    lines = [
        f"可执行/二进制文件静态摘要：{filename}",
        f"文件大小：{len(data)} 字节",
        f"格式识别：{_binary_format(data)}",
        f"文件头（最多 32 字节）：{data[:32].hex(' ')}",
    ]
    try:
        entries = _executable_archive_entries(filename, data)
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise ValueError(f"无法读取程序包目录：{exc}") from exc
    if entries:
        lines.append("程序包条目：\n" + "\n".join(entries))
    strings = _binary_strings(data)
    if strings:
        lines.append("可打印字符串（最多 100 条；未执行文件）：\n" + "\n".join(strings))
    lines.append("注意：该二进制文件未被执行；此处仅提供格式、头部、程序包目录和有限字符串摘要。")
    return "\n".join(lines)


def _extract_archive_text(filename, data):
    parts = []
    total_size = 0

    def append_member(member_name, member_data):
        nonlocal total_size
        total_size += len(member_data)
        if total_size > MAX_OFFICE_ARCHIVE_BYTES:
            raise ValueError("压缩包解压后的内容过大。")
        if not _supported_archive_member(member_name):
            return
        safe_name = member_name.replace("\\", "/").rsplit("/", 1)[-1]
        text = _extract_attachment_text(safe_name, member_data, allow_archives=False)
        parts.append(f"[压缩包文件：{safe_name}]\n{text}")

    try:
        if filename.lower().endswith(".zip"):
            with zipfile.ZipFile(BytesIO(data)) as archive:
                members = archive.infolist()
                if len(members) > 10_000:
                    raise ValueError("压缩包内文件数量过多。")
                if sum(member.file_size for member in members) > MAX_OFFICE_ARCHIVE_BYTES:
                    raise ValueError("压缩包解压后的内容过大。")
                for member in members:
                    if member.is_dir() or not _supported_archive_member(member.filename):
                        continue
                    if member.file_size > MAX_OFFICE_ARCHIVE_BYTES:
                        raise ValueError("压缩包内文件过大。")
                    append_member(member.filename, archive.read(member))
        else:
            with tarfile.open(fileobj=BytesIO(data), mode="r|*") as archive:
                declared_size = 0
                member_count = 0
                for member in archive:
                    member_count += 1
                    if member_count > 10_000:
                        raise ValueError("压缩包内文件数量过多。")
                    if member.isfile():
                        declared_size += member.size
                        if declared_size > MAX_OFFICE_ARCHIVE_BYTES:
                            raise ValueError("压缩包解压后的内容过大。")
                    if not member.isfile() or not _supported_archive_member(member.name):
                        continue
                    if member.size > MAX_OFFICE_ARCHIVE_BYTES:
                        raise ValueError("压缩包内文件过大。")
                    stream = archive.extractfile(member)
                    if stream is not None:
                        append_member(member.name, stream.read(MAX_OFFICE_ARCHIVE_BYTES + 1))
    except (OSError, EOFError, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise ValueError(f"无法读取压缩包：{exc}") from exc

    if not parts:
        raise ValueError("压缩包中没有可处理的文本日志或流量抓包文件。")
    return "\n\n".join(parts)


def extract_attachment_text(filename, data):
    return _extract_attachment_text(filename, data)


def _extract_attachment_text(filename, data, allow_archives=True):
    suffix = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    lower_filename = filename.lower()
    if suffix in {"pcap", "cap"}:
        return _extract_pcap_text(data)
    if suffix == "pcapng":
        return _extract_pcapng_text(data)
    if suffix in {"pdf", "docx", "pptx", "xlsx"}:
        try:
            if suffix == "pdf":
                reader = PdfReader(BytesIO(data), strict=False)
                if reader.is_encrypted:
                    raise ValueError("PDF 已加密，无法读取。")
                text = "\n".join(page.extract_text() or "" for page in reader.pages)
            else:
                text = _extract_office_text(filename, data)
        except (PyPdfError, ValueError, EOFError) as exc:
            raise ValueError(f"无法读取文档：{exc}") from exc
        except (KeyError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
            raise ValueError(f"无法读取 Office 文档：{exc}") from exc
        if not text.strip():
            raise ValueError("文档中没有可提取的文本（扫描版 PDF 暂不支持 OCR）。")
        return text

    if allow_archives and suffix == "zip":
        return _extract_archive_text(filename, data)
    if allow_archives and lower_filename.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        return _extract_archive_text(filename, data)
    if allow_archives and suffix in {"gz", "bz2", "xz"}:
        try:
            source = BytesIO(data)
            if suffix == "gz":
                decompressor = gzip.GzipFile(fileobj=source)
            elif suffix == "bz2":
                decompressor = bz2.BZ2File(source)
            else:
                decompressor = lzma.LZMAFile(source)
            with decompressor:
                unpacked = decompressor.read(MAX_OFFICE_ARCHIVE_BYTES + 1)
        except (OSError, EOFError, lzma.LZMAError) as exc:
            raise ValueError(f"无法解压 {filename}：{exc}") from exc
        if len(unpacked) > MAX_OFFICE_ARCHIVE_BYTES:
            raise ValueError("压缩文件解压后的内容过大。")
        inner_name = filename.rsplit(".", 1)[0]
        return _extract_attachment_text(inner_name, unpacked, allow_archives=False)

    if "." + suffix in EXECUTABLE_EXTENSIONS:
        return _extract_binary_summary(filename, data)
    return _decode_text(filename, data)
