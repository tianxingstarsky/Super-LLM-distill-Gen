"""Use PyTorch's efficient attention for native full SFT on CUDA builds without Flash."""
from contextlib import nullcontext


def full_sft_attention():
    """Scope kernel selection to the training thread. Leave the HF registry and other models alone."""
    import torch
    from torch.backends import cuda

    if not torch.cuda.is_available() or cuda.is_flash_attention_available():
        return nullcontext()

    from transformers.integrations.sdpa_attention import repeat_kv

    sdpa = torch.nn.functional.scaled_dot_product_attention

    class GroupedAttention(torch.overrides.TorchFunctionMode):
        def __torch_function__(self, func, types, args=(), kwargs=None):
            options = kwargs or {}
            if func is torch.Tensor.backward and len(args) == 1 and type(args[0]) is torch.Tensor:
                # PyTorch pops this mode while dispatching Tensor.backward. Re-enter
                # it at the functional entry point so checkpoint replay uses the
                # same grouped attention kernel and saved tensors as the forward.
                with self:
                    return torch.autograd.backward(
                        args[0],
                        grad_tensors=options.get("gradient"),
                        retain_graph=options.get("retain_graph"),
                        create_graph=options.get("create_graph", False),
                        inputs=options.get("inputs"),
                    )
            if (func is sdpa and len(args) == 3 and options.get("enable_gqa")
                    and options.get("is_causal") and options.get("attn_mask") is None
                    and not options.get("dropout_p") and args[0].is_cuda):
                query, key, value = args
                native = cuda.SDPAParams(query, key, value, None, 0.0, True, True)
                if (query.ndim == 4 and key.shape == value.shape and query.size(2) == key.size(2)
                        and query.size(1) > key.size(1) and query.size(1) % key.size(1) == 0
                        and not cuda.can_use_cudnn_attention(native)
                        and not cuda.can_use_efficient_attention(native)):
                    # Keep grouped weights. Expand only this layer's K/V activations, so
                    # the fused kernel can run without an O(sequence length²) score matrix.
                    groups = query.size(1) // key.size(1)
                    keys, values = repeat_kv(key, groups), repeat_kv(value, groups)
                    expanded = cuda.SDPAParams(query, keys, values, None, 0.0, True, False)
                    if cuda.can_use_efficient_attention(expanded):
                        return sdpa(query, keys, values, **dict(options, enable_gqa=False))
            return func(*args, **options)

    return GroupedAttention()
