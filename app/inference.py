"""Single, lazily loaded Z-Image pipeline shared by all local requests."""
import base64
import binascii
import hashlib
import io
import os
import re
import secrets
import threading
import time
import uuid
from pathlib import Path

os.environ.setdefault("HF_HOME", str(Path(__file__).resolve().parent.parent / ".cache" / "huggingface"))

MODEL = "Tongyi-MAI/Z-Image-Turbo"
REVISION = "f332072aa78be7aecdf3ee76d5c247082da564a6"
OUTPUT = Path(os.environ.get("ZTURBO_OUTPUT", "outputs"))


class BusyError(Exception):
    pass


class StorageError(Exception):
    pass


def ensure_output_dir():
    """Create the output directory, or fail before inference if it cannot be used.

    If the host deletes a bind-mounted output directory, the container keeps
    the deleted directory: it still "exists" and looks writable, but creating
    files fails. A link count of zero identifies it.
    """
    try:
        OUTPUT.mkdir(parents=True, exist_ok=True)
        deleted = os.stat(OUTPUT).st_nlink == 0
    except OSError as exc:
        raise StorageError(f"The output folder cannot be used: {exc.strerror}.") from exc
    if deleted:
        raise StorageError("The output folder was deleted while the server was running. Recreate it "
                           "(mkdir outputs) and restart the server (docker compose restart).")


def skip_full_attention_mask():
    """Drop the all-true attention mask Z-Image passes for single-image batches.

    PyTorch SDPA cannot use its Flash Attention kernel when any mask is given;
    an all-true mask has no effect, so removing it is exact up to kernel rounding.
    """
    import diffusers.models.transformers.transformer_z_image as z_image
    dispatch = z_image.dispatch_attention_fn
    if getattr(dispatch, "_zturbo_skips_mask", False):
        return

    def dispatch_without_full_mask(*args, attn_mask=None, **kwargs):
        if attn_mask is not None and attn_mask.shape[0] == 1 and bool(attn_mask.all()):
            attn_mask = None
        return dispatch(*args, attn_mask=attn_mask, **kwargs)

    dispatch_without_full_mask._zturbo_skips_mask = True
    z_image.dispatch_attention_fn = dispatch_without_full_mask


def load_fp8_pipeline(torch):
    """Load every component on the GPU with FP8 transformer and text encoder weights."""
    try:
        from torchao.quantization import (Float8DynamicActivationFloat8WeightConfig,
                                          Float8WeightOnlyConfig, PerTensor, quantize_)
    except ImportError as exc:
        raise RuntimeError("ZTURBO_MODE=fp8 requires torchao; install requirements.txt.") from exc
    from diffusers import ZImagePipeline, ZImageTransformer2DModel
    from transformers import Qwen3Model
    # Quantize each large component right after loading it so both never sit
    # on the GPU in BF16 at the same time. Per-row FP8 scaling is unavailable
    # for this GPU generation in the pinned PyTorch, so use per-tensor scaling.
    transformer = ZImageTransformer2DModel.from_pretrained(
        MODEL, subfolder="transformer", revision=REVISION, torch_dtype=torch.bfloat16, device_map="cuda")
    quantize_(transformer, Float8DynamicActivationFloat8WeightConfig(granularity=PerTensor()))
    torch.cuda.empty_cache()
    text_encoder = Qwen3Model.from_pretrained(
        MODEL, subfolder="text_encoder", revision=REVISION, dtype=torch.bfloat16, device_map="cuda")
    quantize_(text_encoder, Float8WeightOnlyConfig())
    torch.cuda.empty_cache()
    pipe = ZImagePipeline.from_pretrained(
        MODEL, revision=REVISION, torch_dtype=torch.bfloat16,
        transformer=transformer, text_encoder=text_encoder)
    pipe.vae.to("cuda")
    return pipe


def resolve_seed(value):
    """Resolve a numeric or textual seed to a deterministic 31-bit integer."""
    if value is None:
        return secrets.randbelow(2**31)
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return secrets.randbelow(2**31)
        if len(value) > 128:
            raise ValueError("Text seed must be at most 128 characters.")
        if re.fullmatch(r"[+-]?[0-9]+", value):
            value = int(value)
        else:
            digest = hashlib.sha256(value.encode("utf-8")).digest()
            return int.from_bytes(digest[:4], "big") & 0x7fffffff
    if type(value) is not int or not 0 <= value <= 2147483647:
        raise ValueError("Seed must be text or an integer between 0 and 2147483647.")
    return value


def decode_image(data, mode, width, height):
    from PIL import Image, UnidentifiedImageError
    if not isinstance(data, str) or len(data) > 8_000_000 or not data.startswith("data:image/png;base64,"):
        raise ValueError("Images must be PNG data within the size limit.")
    try:
        raw = base64.b64decode(data.partition(",")[2], validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "PNG" or image.size != (width, height):
                raise ValueError("Image and mask dimensions must match the selected size.")
            return image.convert(mode)
    except (binascii.Error, UnidentifiedImageError, OSError) as exc:
        raise ValueError("Invalid image data.") from exc


class Generator:
    def __init__(self):
        self.lock = threading.Lock()
        self.pipe = None
        self.inpaint_pipe = None
        self.img2img_pipe = None
        self.state = "idle"

    def generate(self, prompt, width=1024, height=1024, seed=None, image=None, mask=None, strength=None):
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
            raise ValueError("Prompt must contain 1 to 4000 characters.")
        for value in (width, height):
            if type(value) is not int or value < 512 or value > 1024 or value % 32:
                raise ValueError("Width and height must be between 512 and 1024 and divisible by 32.")
        seed = resolve_seed(seed)
        if mask is not None and image is None:
            raise ValueError("Both an image and a mask are required for editing.")
        if strength is not None and (image is None or mask is not None):
            raise ValueError("Strength applies only to image-to-image generation without a mask.")
        if image is not None and mask is None:
            # Image-to-image: the source (for example a collage of ingredient
            # images) is partly noised, then redrawn to follow the prompt.
            if strength is None:
                strength = 0.8
            if type(strength) not in (int, float) or not 0.2 <= strength <= 1:
                raise ValueError("Strength must be a number between 0.2 and 1.")
            image = decode_image(image, "RGB", width, height)
        elif image is not None:
            image = decode_image(image, "RGB", width, height)
            mask = decode_image(mask, "L", width, height)
            if mask.getbbox() is None:
                raise ValueError("Paint the area to edit before generating.")
        ensure_output_dir()
        if not self.lock.acquire(blocking=False):
            raise BusyError("Another image is being generated. Please try again later.")
        started = time.monotonic()
        try:
            import torch
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA GPU unavailable. Check the NVIDIA driver and nvidia-smi.")
            if not torch.cuda.is_bf16_supported():
                raise RuntimeError("The current GPU or driver does not support BF16.")
            if self.pipe is None:
                self.state = "loading"
                from diffusers import ZImagePipeline
                skip_full_attention_mask()
                mode = os.environ.get("ZTURBO_MODE", "fp8")
                if mode == "fp8":
                    pipe = load_fp8_pipeline(torch)
                elif mode == "balanced":
                    # Keep headroom for activations and the VAE, and load components
                    # directly onto their assigned devices instead of staging all
                    # weights in host RAM first.
                    gpu_gib = torch.cuda.get_device_properties(0).total_memory / 1024**3
                    gpu_budget = max(1, int(gpu_gib - 2))
                    pipe = ZImagePipeline.from_pretrained(
                        MODEL, revision=REVISION, torch_dtype=torch.bfloat16,
                        device_map="balanced", max_memory={0: f"{gpu_budget}GiB"})
                elif mode in ("offload", "gpu"):
                    pipe = ZImagePipeline.from_pretrained(MODEL, revision=REVISION, torch_dtype=torch.bfloat16)
                    if mode == "offload":
                        pipe.enable_model_cpu_offload()
                    else:
                        pipe.to("cuda")
                else:
                    raise ValueError("ZTURBO_MODE must be fp8, balanced, offload, or gpu.")
                self.pipe = pipe
            self.state = "generating"
            torch.cuda.reset_peak_memory_stats()
            with torch.inference_mode():
                kwargs = dict(prompt=prompt.strip(), width=width, height=height,
                              num_inference_steps=9, guidance_scale=0.0,
                              generator=torch.Generator("cuda").manual_seed(seed))
                if image is not None and mask is None:
                    from diffusers import ZImageImg2ImgPipeline
                    if self.img2img_pipe is None:
                        self.img2img_pipe = ZImageImg2ImgPipeline(**self.pipe.components)
                    kwargs.update(image=image, strength=float(strength))
                    image = self.img2img_pipe(**kwargs).images[0]
                elif image is not None:
                    from diffusers import ZImageInpaintPipeline
                    if self.inpaint_pipe is None:
                        self.inpaint_pipe = ZImageInpaintPipeline(**self.pipe.components)
                    kwargs.update(image=image, mask_image=mask, strength=1.0)
                    image = self.inpaint_pipe(**kwargs).images[0]
                else:
                    image = self.pipe(**kwargs).images[0]
            ensure_output_dir()
            image_id = str(uuid.uuid4())
            image.save(OUTPUT / f"{image_id}.png")
            return {"image_id": image_id, "url": f"/images/{image_id}.png", "seed": seed,
                    "width": width, "height": height,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                    "peak_vram_mb": round(torch.cuda.max_memory_allocated() / 1024**2)}
        finally:
            self.state = "ready" if self.pipe is not None else "idle"
            self.lock.release()
