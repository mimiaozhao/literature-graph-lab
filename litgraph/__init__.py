"""Local evidence-aware literature graph workbench."""
__version__ = "0.3.0"
def __getattr__(name):
    if name == "LiteratureLab":
        from .service import LiteratureLab
        return LiteratureLab
    raise AttributeError(name)
