# Z-Image Studio

A local web interface for [Z-Image-Turbo](https://huggingface.co/Tongyi-MAI/Z-Image-Turbo), with example prompts for Bai Dau beach and Notre-Dame Cathedral Basilica of Saigon, plus masked image editing. Images are generated locally and saved as PNG files in `outputs/`. Generated scenes are creative interpretations and may not accurately represent real places.

## Requirements

- Linux with an NVIDIA GPU, a working NVIDIA driver (`nvidia-smi`), CUDA, and BF16 support. GPU memory requirements depend on image dimensions and the environment; CPU offload may help on memory-constrained GPUs but requires sufficient available system RAM and swap.
- Python 3.10 with pip and venv, or Docker with NVIDIA Container Toolkit.
- An internet connection for the initial installation and model download. The model and main library versions are pinned. Allow sufficient disk space for the approximately 33 GB model, libraries, cache, and generated images.

## Run with Python

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install torch==2.7.1 --index-url https://download.pytorch.org/whl/cu128
pip install -r requirements.txt
python -m app.server
```

Open <http://127.0.0.1:7603>. The first generation downloads and loads the model and can take a long time. By default (`ZTURBO_MODE=fp8`), the transformer uses FP8 weights and activations and the text encoder uses FP8 weights, so all components fit on a 16 GB GPU; FP8 slightly changes image details compared with BF16. Alternative modes are `ZTURBO_MODE=balanced` (BF16; the device map keeps the transformer on the GPU and runs the text encoder on the CPU), `ZTURBO_MODE=offload` (CPU offload) and `ZTURBO_MODE=gpu` (all components on the GPU in BF16); `offload` and `gpu` can require substantially more available memory. In every mode, the all-true attention mask Z-Image passes for single images is dropped so PyTorch can use its Flash Attention kernel. The default model cache is `.cache/huggingface` in this project; set `HF_HOME` to change it. Set `ZTURBO_OUTPUT` to change the output directory.

## Run with Docker

Once `nvidia-smi` works on the host and NVIDIA Container Toolkit is configured for Docker:

```bash
docker compose up -d --build
```

Stop the application with `docker compose stop`. Start it again with `docker compose start`. To view logs, run `docker compose logs -f`. Stopping does not delete the model or images.

The existing `.cache/huggingface` and `outputs` directories are bind-mounted into the container, so Docker shares the local model cache and images with the Python setup. The container uses UID and GID 1000 by default; set `ZTURBO_UID` and `ZTURBO_GID` if the directories belong to a different user. Set `ZTURBO_MODE` in the environment before running Compose to select `fp8` (default), `balanced`, `offload`, or `gpu`. The server uses host networking and listens only on host loopback port 7603; use it on a trusted Linux machine. For remote access, establish an SSH tunnel with `ssh -L 7603:127.0.0.1:7603 user@host`, then open localhost on your computer.

## Showcase

Open `/showcase` directly to browse generated PNGs, newest first. The page is intentionally not linked from the main interface. It lists images in the configured output directory; hiding the link is not access control, so anyone who can reach the server can access the gallery unless a separate authentication layer protects it.

## Combine ingredient images

Paste images into the page (Ctrl+V), drop them on the prompt or the **Ingredients** area, or add files with **+**; up to eight images, each under 10 MB. They are arranged on a collage with the selected dimensions: drag an image to move it, drag its corner handle to resize it, and press Delete to remove the selected image. **Auto layout** arranges them in a grid, and the color swatch sets the background behind them. When you generate, the collage is redrawn to follow the prompt using image-to-image with the same Z-Image-Turbo model. **Change** controls how much is redrawn: about 70% keeps the collage layout and visible edges, 80% (default) blends the images into one scene, and 95% or more keeps mainly the colors and composition. The model does not identify or preserve specific subjects from the images; describe the result you want in the prompt. Ingredient images and the collage are not saved; only the result is. Ingredients and **Edit an image** cannot be used together.

## Edit an image

Choose an image under **Edit an image**, paint over the area to replace, and enter a prompt describing the desired result. The selected region is inpainted using the existing Z-Image-Turbo model; this is not identity-preserving face swap or an instruction-tuned image editor, so results may vary. The uploaded image is resized to the selected dimensions (changing dimensions clears the mask); use matching aspect ratios to avoid distortion. Use **Remove image** to return to text-to-image generation. Uploaded source images and masks are held in memory during the request; only the resulting PNG is saved locally.

## Operations and scope

- Only one inference runs at a time; concurrent requests receive HTTP 409. The seed accepts a number or up to 128 characters of text. Text is trimmed and converted deterministically using the low 31 bits of the first four SHA-256 bytes; it is case-sensitive. Empty seeds are random. The result includes the actual numeric seed for reproducibility within the same environment, mode, and library versions; images generated before the FP8 and attention changes may not reproduce exactly. A seed does not preserve an existing image when the prompt changes.
- The first generation includes model loading time. The interface shows elapsed time and peak allocated VRAM. Generated images are not automatically deleted; manage disk usage in the output directory or volume.
- If `nvidia-smi` fails or `/dev/nvidia*` is missing, fix the host NVIDIA driver first. If inference runs out of VRAM, try smaller dimensions, reduce other GPU workloads, or experiment with CPU offload when sufficient system RAM is available. Check server logs for diagnostics.
- The browser origin is restricted to localhost. If accessing through a trusted local proxy, set `ZTURBO_ALLOWED_ORIGINS` to its exact origin (or a comma-separated list) in the environment or in the Git-ignored `.env` file. Only configure origins you trust. This does not add authentication.
- The web server has no authentication and is intended for localhost only. Do not expose it publicly, including through a tunnel. The MCP service, OAuth, Cloudflare Tunnel, and Claude integration described in `PLAN.md` are not implemented. Authentication must be designed and tested before remote public access.
- Inference parameters follow the [model card](https://huggingface.co/Tongyi-MAI/Z-Image-Turbo): BF16, nine steps, and zero guidance. The model is licensed under Apache 2.0; see its repository for license notices.

## Example benchmark

An RTX 5060 Ti 16 GB in the default `fp8` mode generated a 1024×1024 image in 13.9 seconds with the model already loaded (peak PyTorch allocation: 12,748 MiB); the first request, including model loading and quantization, took 33.4 seconds. In the same session, the BF16 `balanced` mode took about 18.5 seconds per warm 1024×1024 image.

Earlier measurement in `balanced` mode: An RTX 5060 Ti 16 GB with the balanced device map generated a 512×512 image in 22.3 seconds including model loading (peak PyTorch allocation: 12,697 MiB), followed by a 1024×1024 image in 18.6 seconds with the model already loaded (peak: 14,398 MiB). Times include saving the PNG and vary by workload and system state. Full-GPU loading ran out of VRAM on that system; CPU offload exhausted available host memory. The generated examples are local and excluded from Git.
