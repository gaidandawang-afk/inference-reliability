FROM nvidia/cuda@sha256:7012e535a47883527d402da998384c30b936140c05e2537158c80b8143ee7425 AS cuda
FROM vllm/vllm-openai@sha256:e2fccad6e164335e32556f6d244f5fe06b31d23b12e94f0ee6f1499d000cfa47
COPY --from=cuda /usr/local/cuda-12.1 /usr/local/cuda-12.1
COPY cutlass /opt/cutlass
COPY before /opt/vllm-before
ENV CUDA_HOME=/usr/local/cuda-12.1 PATH=/usr/local/cuda-12.1/bin:${PATH} TORCH_CUDA_ARCH_LIST=9.0 MAX_JOBS=16 NVCC_THREADS=2
WORKDIR /opt/vllm-before
RUN python3 setup.py build_ext --inplace
COPY after /opt/vllm-after
RUN cp /opt/vllm-before/vllm/*.so /opt/vllm-after/vllm/
ENV PYTHONPATH=/opt/vllm-before PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT []
CMD ["sleep", "infinity"]
ARG PIP_INDEX_URL=https://mirrors.huaweicloud.com/repository/pypi/simple
RUN python3 -m pip install --no-cache-dir --no-deps nvidia-cublas-cu12==12.4.5.8
RUN printf '__commit__ = "7bd82002ae0e7ee8c4e5da0d43cfe0fd85372b4a"\n' > /opt/vllm-before/vllm/commit_id.py \
    && printf '__commit__ = "3f8d42c81fe8d3842a9e05c9f5d98290b7f79736"\n' > /opt/vllm-after/vllm/commit_id.py
RUN mkdir -p /opt/vllm-revisions \
    && for side in before after; do \
         tree=/opt/vllm-$side; \
         commit=$(python3 -c "exec(open('$tree/vllm/commit_id.py').read()); print(__commit__)") && \
         printf '%s\n' "$commit" > "$tree/.harness-git-commit" && \
         ln -s "$tree" "/opt/vllm-revisions/$commit" || exit 1; \
       done
