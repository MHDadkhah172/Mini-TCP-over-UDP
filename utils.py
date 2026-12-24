import hashlib
import os


def compute_sha256(filepath: str) -> str:
    """Calculate the SHA-256 hash of a file to verify integrity."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def generate_sample_file(filepath: str = "sample.bin", size_bytes: int = 512000):
    """Create a random binary test file (512,000 bytes by default)."""
    with open(filepath, "wb") as f:
        f.write(os.urandom(size_bytes))
    print(f"Generated {filepath} ({size_bytes} bytes)")


if __name__ == "__main__":
    generate_sample_file()