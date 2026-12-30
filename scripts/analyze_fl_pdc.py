"""Summarize a stereo float WAV capture. Identical channels cannot separate sources."""
import argparse
from array import array
from pathlib import Path
import struct
import sys
import xml.etree.ElementTree as ET


def analyze(path: Path) -> ET.Element:
    with path.open('rb') as stream:
        header = stream.read(12)
        if header[:4] != b'RIFF' or header[8:] != b'WAVE':
            raise ValueError('Expected RIFF WAVE')
        fmt = data = None
        while chunk := stream.read(8):
            if len(chunk) != 8:
                raise ValueError('Truncated chunk header')
            tag, size = struct.unpack('<4sI', chunk)
            content = stream.read(size)
            if len(content) != size:
                raise ValueError('Truncated chunk')
            if size % 2:
                stream.read(1)
            if tag == b'fmt ':
                fmt = content
            elif tag == b'data':
                data = content
    if not fmt or data is None or len(fmt) < 16:
        raise ValueError('Missing format or audio data')
    encoding, channels, rate, _, _, bits = struct.unpack_from('<HHIIHH', fmt)
    if (encoding, channels, bits) != (3, 2, 32) or len(data) % 8:
        raise ValueError('Expected stereo 32-bit IEEE float WAV')
    samples = array('f')
    samples.frombytes(data)
    if sys.byteorder != 'little':
        samples.byteswap()
    left, right = samples[::2], samples[1::2]
    difference = max((abs(a - b) for a, b in zip(left, right)), default=0)
    root = ET.Element('capture-analysis', file=path.name, sample_rate=str(rate),
                      frames=str(len(left)), channels='2')
    ET.SubElement(root, 'peak', left=str(max(map(abs, left), default=0)),
                  right=str(max(map(abs, right), default=0)))
    ET.SubElement(root, 'channel-difference', maximum_absolute=str(difference))
    ET.SubElement(root, 'limitation').text = (
        'Channels are identical; direct and wrapped sources cannot be separated. '
        'Relative latency and host compensation are undetermined.' if difference == 0 else
        'Channel differences alone do not identify the sources or establish compensation.')
    ET.indent(root)
    return root


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    ET.ElementTree(analyze(args.capture)).write(args.output, encoding='utf-8', xml_declaration=True)
