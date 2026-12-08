"""Read the public TongdaXin 880003 minute quote as a separate index."""
import socket
import struct
import time
import zlib


HOSTS = ('180.153.18.170', '119.147.212.81', '106.120.74.86')
PORT = 7709
TIMEOUT = 2.5
SETUP = tuple(bytes.fromhex(packet) for packet in (
    '0c0218930001030003000d0001',
    '0c0218940001030003000d0002',
    '0c031899000120002000db0fd5d0c9ccd6a4a8af0000008fc22540130000d500c9ccbdf0d7ea00000002',
))
MINUTE_REQUEST = bytes.fromhex('0c01300001010d000d00b40f0000000001383830303033')


def _signed_field(payload, offset):
    first = payload[offset]
    field = first & 0x3f
    byte = first
    for shift in (6, 13, 20, 27):
        if not byte & 0x80:
            break
        offset += 1
        byte = payload[offset]
        field |= (byte & 0x7f) << shift
    if byte & 0x80:
        raise ValueError('通达信分时字段过长')
    return (-field if first & 0x40 else field), offset + 1


def parse_prices(payload):
    if len(payload) < 6:
        raise ValueError('通达信分时响应不完整')
    count = struct.unpack_from('<H', payload)[0]
    if count > 240:
        raise ValueError('通达信分时点数无效')
    prices, cents, offset = [], 0, 6
    try:
        for _ in range(count):
            change, offset = _signed_field(payload, offset)
            _, offset = _signed_field(payload, offset)
            _, offset = _signed_field(payload, offset)
            cents += change
            if cents <= 0:
                raise ValueError('通达信分时价格无效')
            prices.append(cents / 100)
    except IndexError as exc:
        raise ValueError('通达信分时记录截断') from exc
    return prices


def _read_exact(connection, length, remaining):
    result = bytearray()
    while len(result) < length:
        connection.settimeout(remaining())
        chunk = connection.recv(length - len(result))
        if not chunk:
            raise OSError('通达信服务器断开连接')
        result.extend(chunk)
    return bytes(result)


def _request(connection, packet, remaining):
    connection.settimeout(remaining())
    connection.sendall(packet)
    header = _read_exact(connection, 16, remaining)
    packed, size = struct.unpack_from('<HH', header, 12)
    payload = _read_exact(connection, packed, remaining)
    if packed != size:
        decoder = zlib.decompressobj()
        payload = decoder.decompress(payload, size + 1)
        if len(payload) != size or not decoder.eof:
            raise ValueError('通达信分时解压长度无效')
    return payload


def average_series(day, previous, check):
    """Return a verified prior close and the 09:31–15:00 prices for `day`."""
    deadline = time.monotonic() + 8

    def remaining():
        check()
        time_left = deadline - time.monotonic()
        if time_left <= 0:
            raise TimeoutError('通达信请求超时')
        return min(time_left, TIMEOUT)

    def query(connection, quote_date):
        packet = bytearray(MINUTE_REQUEST)
        struct.pack_into('<I', packet, 12, int(quote_date.replace('-', '')))
        return parse_prices(_request(connection, packet, remaining))

    for host in HOSTS:
        try:
            with socket.create_connection((host, PORT), timeout=remaining()) as connection:
                for packet in SETUP:
                    _request(connection, packet, remaining)
                prior = query(connection, previous)
                prices = query(connection, day)
                if len(prior) == 240 and prices:
                    return prior[-1], prices
        except (OSError, ValueError, zlib.error):
            continue
    raise OSError('通达信未返回有效分时或前收盘数据')
