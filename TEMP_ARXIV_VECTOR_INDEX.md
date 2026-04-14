# Temporary ArXiv Vector Index Notes

Captured before the arXiv schema cleanup so the expensive vector index can be
rebuilt once after table-shape changes are finished.

```sql
CREATE INDEX arxiv_vector_index
ON public.arxiv
USING vchordrq (vector halfvec_l2_ops)
WITH (options='
           residual_quantization = true
           [build.internal]
           lists = [6500]
           build_threads = 4
           spherical_centroids = false
       ');
```
