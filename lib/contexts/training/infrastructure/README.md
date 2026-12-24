# Local training adapters

`full_sft_attention.py` scopes CUDA backend selection to the full SFT training thread. For causal grouped-query attention without a mask or dropout on builds without FlashAttention, it uses Transformers' K/V expansion only when native grouped kernels are unavailable and PyTorch accepts the expanded tensors for efficient attention. The same mode runs during activation checkpoint replay. `tests/test_full_language_weights.py` compares the checkpointed forward pass and gradients after `Tensor.backward` with the native math kernel.

`visual_latex.py` preflights both splits with the local Qwen3.5 processor and
indexes only the train stream in temporary storage. The shared Trainer receives
one complete multimodal batch per fetch, including pixel values, image grid and
token types. Preflight checks the actual patch grid, merged token count and
effective glyph size. `qwen_processed_image` reverses the spatial groups,
temporal padding and channel normalization in the actual Qwen2VL processor
tensor. Preflight also measures contrast, edge strength and glyph height on
the reconstructed RGB input. A review flag blocks the full batch before loading
weights. Readability diagnostics stay separate from the existing checkpoint
identity. Vocabulary projection begins one position before the first target
so shifted loss includes its prediction. LoRA covers the visual merger and
language linear layers. See [usage](../README.md#学术裁图转录训练).

New full-language SFT runs screen assistant targets before tokenization. The preflight lists the held count and up to sixteen source lines, turn indices and character spans. It reports `turns_by_effort` for included reasoning turns using the inclusive `reasoning_char_bounds`. Direct answers are counted separately. Source JSONL stays intact. A training run freezes this selection in `full-sft-target-policy.json`. An older run with an existing model training identity keeps its original selection. Full-SFT checks run in `tests/test_full_sft_cli.py`.

`filesystem.py` freezes source and model identities, reuses the datasets API for
encoding, authenticates completed stage artifacts and commits receipts before
advancing. Existing experiment manifests are not overwritten during recovery.
`report.py` reads those receipts and complete per-case checkpoints, checks
externally supplied assessment identities and renders the full local report.
Completeness and usability rules remain in domain; an unreviewed output is
never presented as a semantic pass.

`transformers_backend.py` implements the optional local validation port with
Hugging Face Transformers `Trainer`, PEFT and bitsandbytes. It consumes already
encoded examples and preserves their labels; it does not create training data,
discard system messages or rewrite reasoning. Optional ML packages are imported
only when a method is called.

For the adapter-validation experiment, the ordered sampler is a Trainer extension for a single curriculum pass over
CPT examples followed by SFT examples. The standard Trainer owns optimization,
gradient accumulation, checkpoint writing and the epoch counter for this experiment.

For native full-language SFT, `full_sft_inputs.py` indexes complete assistant turns on disk. `full_language.py` updates the language backbone with bitsandbytes AdamW and writes recoverable progress. `qwen35_weights.py` preserves the checkpoint's Gated DeltaNet precision on load and export. The native checkpoint includes the original visual and auxiliary tensors. The training receipt records parameter coverage and the exact input digest.

Training writes a model/example/config identity before loading weights. Standard
Trainer checkpoints default to every optimizer step, retaining two, and include adapter digests. They are resumed
through `get_last_checkpoint` / `resume_from_checkpoint`; a changed identity or
adapter is rejected. A finished receipt is reused only after file hashes match.
No resume starts a second epoch. Uncheckpointed optimizer progress requires
explicit recovery rather than silently repeating training.
If recorded progress/failure is newer than the last checkpoint, recovery stops.
A started marker with no checkpoint and no explicit zero-step failure also
stops; a hard interruption is not treated as proof that nothing was trained.

Evaluation uses the same local base weights, quantization and official chat
template for all arms. Raw generated token IDs/text, thinking and answer
boundaries, completion reasons and per-case configuration are retained. An
empty answer or output cap is recorded rather than repaired or counted correct.
Optional pre-encoded validation examples use the model's native Hugging Face
forward loss under `torch.inference_mode()`, weighted by shifted, unmasked target
tokens. This supports a quantized baseline without bypassing Trainer's training
guards. Masks are preserved; reference answers enter only this teacher-forced
loss calculation, never generation. No epoch is selected from validation loss,
which is reported separately from generated accuracy.
Sampling records requested and supported settings; unsupported presence penalty
is explicitly not sent, while supported native GenerationConfig fields are used.

The application and composition root supply model paths, immutable examples,
evaluation cases and an optional prompt renderer. This directory does not
download weights, call paid APIs, select experiments or publish artifacts.
Validation combines the scoped application tests with an actual local model
preflight and the resulting private training/evaluation receipts.

`grpo_validation.py` freezes verifiable task splits, authenticates stage artifacts
and applies exact final-answer verification to held-out outputs. `trl_grpo_backend.py`
reuses the local loader/evaluation adapter and delegates policy rollouts, group
advantages and optimization to TRL `GRPOTrainer`. It does not implement GRPO itself.
Native thinking, raw token IDs, sampled rewards and bounded single-pass checkpoints
remain available. `grpo_report.py` renders actual before/after generations, numeric
correctness, separate structural completeness and resource receipts. It does not
certify reasoning semantics from an exact numeric match.

`grpo_tasks.py` reads the explicitly selected, pinned GSM8K source through
Hugging Face datasets, or constructs the offline synthetic fixture. It samples
the original train/test splits before evaluation, keeps source row identities,
and never puts gold explanations or answers into generation messages.

`trl_reward.py` delegates formal-answer equivalence to TRL's official
`accuracy_reward` and Math-Verify. Its supported non-main-thread execution avoids
Windows nested timeout-process failures; an unknown verifier outcome stops the
stage rather than silently skipping or accepting it. Raw native reasoning is
kept outside this answer-only reward input.

`grpo_checkpoint.py` authenticates explicit capacity-only continuations. Model,
tasks, sampling and total epoch budgets stay fixed. Native HF optimizer/RNG
checkpoints retain the consumed step offset, so a larger output ceiling cannot
start a second pass. It shares evaluation bindings with the existing backend,
reuses every early-EOS baseline regardless of correctness, and regenerates caps.
Original packets and native reasoning remain unchanged with explicit provenance.
