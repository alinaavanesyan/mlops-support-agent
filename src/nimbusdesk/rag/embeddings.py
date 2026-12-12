import os
import threading
from pathlib import Path
from typing import Protocol

import numpy as np


class Embedder(Protocol):
    def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]: ...


class InputTooLong(ValueError):
    pass


def vectors(values, count: int, dimensions: int) -> np.ndarray:
    array = np.asarray(values, dtype=np.float32)
    if array.shape != (count, dimensions) or not np.isfinite(array).all():
        raise ValueError("Invalid embedding shape or non-finite value")
    norms = np.linalg.norm(array, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or np.any(norms == 0):
        raise ValueError("Embedding norm must be finite and nonzero")
    return array / norms


class LocalEmbedder:
    """Pinned quantized multilingual E5, CPU only, with no remote inference."""

    def __init__(self, config: dict, *, download: bool = False):
        self.config = config
        self.download = download
        self.cache = os.environ.get("NIMBUS_MODEL_CACHE", "artifacts/model-cache")
        self._lock = threading.Lock()
        self._session = None

    def files(self, *, download: bool = False):
        names = ("tokenizer.json", "onnx/model_quantized.onnx")
        if not download:
            # Do not import the Hub SDK in the HTTP process: SDK initialization can
            # perform discovery/telemetry requests even with local_files_only=True.
            snapshot = (
                Path(self.cache)
                / ("models--" + self.config["model"].replace("/", "--"))
                / "snapshots"
                / self.config["model_revision"]
            )
            paths = [snapshot / name for name in names]
            if not all(path.is_file() for path in paths):
                raise FileNotFoundError("Pinned embedding model is not cached; run indexing")
            return [str(path) for path in paths]

        from huggingface_hub import hf_hub_download

        return [
            hf_hub_download(
                repo_id=self.config["model"],
                revision=self.config["model_revision"],
                filename=name,
                cache_dir=self.cache,
                local_files_only=not download,
            )
            for name in names
        ]

    def available(self) -> bool:
        # Readiness checks only cache presence, never download or run inference.
        try:
            self.files()
            return True
        except Exception:
            return False

    def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        if not texts:
            return []
        with self._lock:
            if self._session is None:
                # Opt out before ORT creates its environment, including initialization events.
                os.environ["ORT_DISABLE_TELEMETRY"] = "1"
                import onnxruntime as ort
                from tokenizers import Tokenizer

                ort.disable_telemetry_events()
                tokenizer_path, model_path = self.files(download=self.download)
                self._tokenizer = Tokenizer.from_file(tokenizer_path)
                self._tokenizer.no_truncation()
                self._tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
                options = ort.SessionOptions()
                options.intra_op_num_threads = 2
                options.inter_op_num_threads = 1
                self._session = ort.InferenceSession(
                    model_path, sess_options=options, providers=["CPUExecutionProvider"]
                )
            result = []
            for start in range(0, len(texts), 8):
                prefix = "query: " if query else "passage: "
                encoded = self._tokenizer.encode_batch(
                    [prefix + t for t in texts[start : start + 8]]
                )
                if max(len(item.ids) for item in encoded) > self.config["max_tokens"]:
                    raise InputTooLong("Embedding input exceeds token budget; shorten query/chunks")
                inputs = {
                    "input_ids": np.array([item.ids for item in encoded], dtype=np.int64),
                    "attention_mask": np.array(
                        [item.attention_mask for item in encoded], dtype=np.int64
                    ),
                    "token_type_ids": np.array([item.type_ids for item in encoded], dtype=np.int64),
                }
                hidden = self._session.run(
                    None, {item.name: inputs[item.name] for item in self._session.get_inputs()}
                )[0]
                mask = inputs["attention_mask"][..., None]
                pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
                result.extend(vectors(pooled, len(encoded), self.config["dimensions"]).tolist())
            return result
