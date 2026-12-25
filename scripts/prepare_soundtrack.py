"""Optional build step. Download only pinned public model files missing locally."""
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

DEST = Path(__file__).resolve().parents[1] / ".media" / "yamnet"
COMMIT = "fc1697c7001385c7aead5a7411cf0474a4812a5d"
ROOT = f"https://huggingface.co/mydubber-org/yamnet-onnx/resolve/{COMMIT}/"
DIGEST = {
    "yamnet.onnx": "844ee869ca5426d12c6aa1876280c40099487bda74827da1ccbeeaffbe7143dd",
    "LICENSE": "4f10acc209addacfad28293315c74c4cd648f771ee1263a748f1781d1e0265e4",
    "yamnet_class_map.csv": "cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2",
}
NOTICE = """YAMNet model Copyright Google LLC. Apache-2.0, see LICENSE.
ONNX conversion from https://huggingface.co/mydubber-org/yamnet-onnx
AudioSet class map by Google, CC BY 4.0 https://creativecommons.org/licenses/by/4.0/
https://research.google.com/audioset/
Unmodified ONNX release 844ee869ca5426d12c6aa1876280c40099487bda74827da1ccbeeaffbe7143dd
"""


def prepare():
    DEST.mkdir(exist_ok=True, parents=True)
    for name, expected in DIGEST.items():
        path = DEST / name
        if path.exists():
            data = path.read_bytes()
        else:
            with urlopen(ROOT + name, timeout=120) as result:
                data = result.read(17_000_000)
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Unexpected {name} digest. Existing files left in place.")
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(data)
        print(f"{name} verified")
    notice = DEST / "NOTICE.txt"
    if not notice.exists():
        with notice.open("x", encoding="utf-8") as stream:
            stream.write(NOTICE)
    elif notice.read_text(encoding="utf-8").strip() != NOTICE.strip():
        raise ValueError("Unexpected YAMNet notice. Check existing attribution.")


if __name__ == "__main__":
    prepare()
