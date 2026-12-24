import struct
from dataclasses import dataclass

# Protocol constants
MSS = 1000  # Max payload size per packet (bytes)
HEADER_FORMAT = "!IIBIHH"  # Big-endian, no padding: 4+4+1+4+2+2 = 17 bytes
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)

# Standard Mini-TCP flags
FLAG_SYN = 0x01
FLAG_ACK = 0x02
FLAG_FIN = 0x04
FLAG_DATA = 0x08

# Extra flags for metadata, flow control (B1), and selective repeat (B2)
FLAG_META = 0x10   # File metadata and final SHA-256 report
FLAG_PROBE = 0x20  # Zero Window Probe packet (B1)
FLAG_SACK = 0x40   # Individual ACK for Selective Repeat (B2)


def internet_checksum(data: bytes) -> int:
    """
    Compute the 16-bit Internet Checksum (RFC 1071).
    Pads with a zero byte if the data length is odd.
    """
    if len(data) % 2 == 1:
        data += b"\x00"

    total = 0
    for i in range(0, len(data), 2):
        word = (data[i] << 8) + data[i + 1]
        total += word

    # Fold 32-bit sum to 16 bits (carry wrap-around)
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)

    return (~total) & 0xFFFF


@dataclass
class Packet:
    seq_num: int
    ack_num: int
    flags: int
    window: int = 65536
    payload: bytes = b""
    checksum: int = 0

    def pack(self) -> bytes:
        """Serialize packet to bytes and compute its checksum."""
        payload_len = len(self.payload)
        # Build header with checksum set to 0 first
        header_no_cksum = struct.pack(
            HEADER_FORMAT,
            self.seq_num & 0xFFFFFFFF,
            self.ack_num & 0xFFFFFFFF,
            self.flags & 0xFF,
            self.window & 0xFFFFFFFF,
            payload_len & 0xFFFF,
            0,
        )
        # Compute checksum over header + payload
        self.checksum = internet_checksum(header_no_cksum + self.payload)
        header = struct.pack(
            HEADER_FORMAT,
            self.seq_num & 0xFFFFFFFF,
            self.ack_num & 0xFFFFFFFF,
            self.flags & 0xFF,
            self.window & 0xFFFFFFFF,
            payload_len & 0xFFFF,
            self.checksum,
        )
        return header + self.payload

    @classmethod
    def unpack(cls, raw_bytes: bytes) -> tuple["Packet", bool]:
        """
        Deserialize bytes into a Packet and verify its checksum.
        Returns (Packet, is_valid). False means the packet is corrupted.
        """
        if len(raw_bytes) < HEADER_SIZE:
            raise ValueError("Packet too short")

        seq_num, ack_num, flags, window, payload_len, recv_checksum = struct.unpack(
            HEADER_FORMAT, raw_bytes[:HEADER_SIZE]
        )
        payload = raw_bytes[HEADER_SIZE : HEADER_SIZE + payload_len]

        # Recompute checksum with checksum field zeroed out
        header_zero = struct.pack(
            HEADER_FORMAT, seq_num, ack_num, flags, window, payload_len, 0
        )
        calc_checksum = internet_checksum(header_zero + payload)
        is_valid = (calc_checksum == recv_checksum) and (len(payload) == payload_len)

        pkt = cls(
            seq_num=seq_num,
            ack_num=ack_num,
            flags=flags,
            window=window,
            payload=payload,
            checksum=recv_checksum,
        )
        return pkt, is_valid

    def has_flag(self, flag: int) -> bool:
        """Check if a specific flag bit is set."""
        return bool(self.flags & flag)