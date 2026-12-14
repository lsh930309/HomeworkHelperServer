"""Star Rail Station 백업의 LZString UTF-16 본문을 메모리에서만 푼다."""


def decompress_srs(body: str) -> str:
    # 각 문자에 15비트가 상위 비트부터 들어 있고, 코드는 하위 비트부터 읽힌다.
    index = remaining = word = 0

    def read_bits(width: int) -> int:
        nonlocal index, remaining, word
        value = 0
        for shift in range(width):
            if not remaining:
                if index == len(body):
                    raise ValueError
                word = ord(body[index]) - 32
                if not 0 <= word < 32768:
                    raise ValueError
                index += 1
                remaining = 15
            remaining -= 1
            value |= ((word >> remaining) & 1) << shift
        return value

    # 0과 1은 새 문자, 2는 종료다. 사전의 다음 번호도 코드로 참조할 수 있다.
    words = ["", "", ""]
    output = []
    previous = ""
    length = 0
    while True:
        code = read_bits(len(words).bit_length())
        if code == 2:
            if word & ((1 << remaining) - 1) or body[index:] not in (" ", "  "):
                raise ValueError
            return "".join(output)
        if code < 2:
            entry = chr(read_bits(8 if code == 0 else 16))
            words.append(entry)
        elif code < len(words):
            entry = words[code]
        elif code == len(words) and previous:
            entry = previous + previous[0]
        else:
            raise ValueError
        length += len(entry)
        if length > 16 * 1024 * 1024 or len(words) > 500_000:
            raise ValueError
        output.append(entry)
        if previous:
            words.append(previous + entry[0])
        previous = entry
