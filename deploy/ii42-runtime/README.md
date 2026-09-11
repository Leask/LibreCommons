# Temporary policy-release document encoders

This is a standalone II42 HTTP document encoder, not a PostgreSQL deployment.
Copy `src/ii42_runtime_server.cc` from the reviewed II42 checkout into a
temporary Docker build context alongside this Dockerfile. Use the exact model
directory and checkout signature from the coordinator database; do not train
or substitute a model during a data release.

For this release, the model signature is
`ef701fdf4b8fda87f4d5f5cd89e91d81ab2f67620b9fff7539172d0180326b8f`.
The service image uses ONNX Runtime GPU 1.29.0, with the downloaded archive
SHA-256 checked during build. The CUDA/PyTorch base supplies shared CUDA/cuDNN
libraries; the service process itself is the C++ II42 runtime.

Run one service per physical GPU, bound explicitly to GPU **0** and **3** on
`huoju@100.89.3.48`. Do not use GPUs 1/2 or a four-GPU distributed job. Bind
listeners to `100.89.3.48`, not the public interface. Mount the coordinator's
model directory read-only and run as UID/GID 65534, with a read-only root FS
and a bounded `/tmp` tmpfs. Ports 8042/8043 belong to this release.

Verify `/health` reports CUDA, `fp16`, the expected model and signature before
using `pilot.sql`. Keep the primary's local query lane. Check GPU utilization,
free device memory, PostgreSQL memory and live API health during a bounded
real-data pilot, not only a short-text microbenchmark.

Current coordinator cap is **4** for both CPU and advertised remote batches.
The service can accept a larger batch, but the published configuration must
remain at the reviewed safe value. The batch-64 experiment failed on long
descriptions and has been stopped. See the release report for the native
unequal-batch failover limitation; do not try to hide it with query fallbacks.

After all builds and semantic backlogs converge:

1. Verify all candidate/serving roots and standby replay.
2. Restore `ii42.runtime_accelerators` to `[]`, keeping local cap 4.
3. Wait for all old build backends and accelerator in-flight requests to drain.
4. Stop only `commons-ii42-encoder-gpu0` and `commons-ii42-encoder-gpu3`.
   The stopped `*-b64` experiment containers may be removed separately after
   retaining their diagnostic evidence. Do not stop unrelated GPU workloads.

No Tailscale installation was needed on the primary: it was already reachable
over its tailnet address. The physical standby does not build indexes and does
not need a remote encoder configuration.
