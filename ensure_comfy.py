"""Start ComfyUI using the same settings as the launcher."""
from app_config import load_apps
from manager import launch

if __name__ == "__main__":
    launch(load_apps()["comfy"])
