import warnings

__version__ = "0.1.0"

# requests works without chardet/charset_normalizer (we always decode JSON/UTF-8 pages);
# don't alarm people with a warning about it.
warnings.filterwarnings("ignore", message="Unable to find acceptable character detection")
