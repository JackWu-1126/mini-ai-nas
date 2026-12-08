"""安裝時下載固定 revision 的中文 CLIP 模型（只在安裝時用，服務執行時不連網）。

用法：python -m nas.tools.fetch_model
"""
import os
import sys

REPO_ID = "OFA-Sys/chinese-clip-vit-base-patch16"
REVISION = "36e679e65c2a2fead755ae21162091293ad37834"
ALLOW_PATTERNS = [
    "config.json",
    "preprocessor_config.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "vocab.txt",
    "pytorch_model.bin",
]
MODEL_DIRNAME = "chinese-clip-vit-base-patch16"


def data_dir():
    return os.environ.get("NAS_DATA_DIR") or os.path.expanduser("~/.local/share/mini-ai-nas")


def model_dir():
    return os.environ.get("NAS_MODEL_DIR") or os.path.join(data_dir(), "models", MODEL_DIRNAME)


def download():
    """下載模型到 model_dir() 並回傳路徑。huggingface_hub 只在這裡 import。"""
    # 必須在 import huggingface_hub 之前設好，避免寫到共用的 ~/.cache/huggingface
    os.environ["HF_HOME"] = os.path.join(data_dir(), "hf")
    from huggingface_hub import snapshot_download

    target = model_dir()
    os.makedirs(target, exist_ok=True)
    snapshot_download(
        repo_id=REPO_ID,
        revision=REVISION,
        allow_patterns=ALLOW_PATTERNS,
        local_dir=target,
    )
    return target


def main():
    try:
        path = download()
    except ImportError as exc:
        print(f"FAIL: huggingface_hub 未安裝（{exc}）", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
