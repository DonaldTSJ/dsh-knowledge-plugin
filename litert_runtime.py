"""Local text retrieval using the pinned EmbeddingGemma 2 LiteRT-LM bundle."""

from importlib.util import find_spec

from setup_kb import verify, weights, windows_x64


class Gemma:
    def __init__(self, model_path):
        self.engine = None
        (self.path, self.size, digest, _), = weights(model_path, 'gemma2')
        self.identity = 'gemma2:litert-lm:retrieval-v1:768:' + digest
        self.digest = digest
        self.verified = False

    def check(self):
        if not windows_x64() or not all(find_spec(m) for m in ('numpy', 'litert_lm')):
            raise ValueError('请在 Windows x64 的模型下载与管理中安装 LiteRT-LM 依赖。')
        if not self.path.is_file() or self.path.stat().st_size != self.size:
            raise ValueError('缺少有效的 EmbeddingGemma 2 权重，请在模型下载与管理中检查。')
        if not self.verified:
            verify(self.path, self.digest)
            self.verified = True
        return self.identity

    def encode(self, texts, query):
        self.check()
        from litert_lm import EmbeddingEngine, EmbeddingOptions, InputOverflowStrategy

        if self.engine is None:
            self.engine = EmbeddingEngine(str(self.path))
        prefix = 'task: search result | query: ' if query else 'title: none | text: '
        options = EmbeddingOptions(normalize=True, output_size=768,
                                   input_overflow_strategy=InputOverflowStrategy.CHUNK_AND_AVERAGE)
        for start in range(0, len(texts), 8):
            batch = [prefix + text for text in texts[start:start + 8]]
            for response in self.engine.compute_embedding_batch(batch, options):
                yield response.embedding

    def close(self):
        if self.engine is not None:
            self.engine.close()
            self.engine = None
