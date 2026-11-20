"""Allowlist of native cleanup commands (DESIGN §2.1, §6.1 invariant 6, §6.4).

whereismygb never runs these: they are shown as text for the user to run. Rules refer to them by
id (``native_cleanup: uv_cache_prune``), so a rule file can never carry command text.
"""

from __future__ import annotations

from dataclasses import dataclass

from whereismygb.rules.model import Localized

__all__ = ["NATIVE_COMMANDS", "NativeCommand"]


@dataclass(frozen=True, slots=True)
class NativeCommand:
    id: str
    command: str
    """Text shown to the user (never executed)."""
    note: Localized


NATIVE_COMMANDS: dict[str, NativeCommand] = {
    c.id: c
    for c in (
        NativeCommand(
            "ollama_rm",
            "ollama list  ->  ollama rm <model>",
            Localized("Remove models you no longer use.", "쓰지 않는 모델을 지웁니다."),
        ),
        NativeCommand(
            "hf_cache_prune",
            "hf cache ls  ->  hf cache rm <repo>  (or: hf cache prune)",
            Localized(
                "Lets the Hugging Face CLI remove whole models or old revisions.",
                "Hugging Face CLI로 모델 전체나 오래된 리비전을 지웁니다.",
            ),
        ),
        NativeCommand(
            "docker_prune_compact",
            "docker system prune  ->  wsl --shutdown  ->  compact the .vhdx (Optimize-VHD)",
            Localized(
                "Free space inside Docker first; the virtual disk only shrinks after compacting.",
                "Docker 안에서 먼저 정리한 뒤 가상 디스크를 압축해야 공간이 줄어듭니다.",
            ),
        ),
        NativeCommand(
            "pnpm_store_prune",
            "pnpm store prune",
            Localized(
                "Removes packages no project references.", "참조되지 않는 패키지를 지웁니다."
            ),
        ),
        NativeCommand(
            "uv_cache_prune",
            "uv cache prune",
            Localized(
                "Removes unused cache entries; hard-linked environments keep working.",
                "쓰이지 않는 캐시 항목을 지웁니다. 하드링크된 환경은 그대로 동작합니다.",
            ),
        ),
        NativeCommand(
            "go_clean_modcache",
            "go clean -modcache",
            Localized("Empties the Go module cache.", "Go 모듈 캐시를 비웁니다."),
        ),
        NativeCommand(
            "go_clean_cache",
            "go clean -cache",
            Localized("Empties the Go build cache.", "Go 빌드 캐시를 비웁니다."),
        ),
        NativeCommand(
            "conda_clean_all",
            "conda clean --all",
            Localized(
                "Removes unused packages and tarballs.", "쓰지 않는 패키지와 압축본을 지웁니다."
            ),
        ),
        NativeCommand(
            "dotnet_nuget_clear",
            "dotnet nuget locals all --clear",
            Localized("Clears the NuGet caches.", "NuGet 캐시를 비웁니다."),
        ),
        NativeCommand(
            "cargo_clean",
            "cargo clean",
            Localized(
                "Run in the project folder to remove its build output.",
                "프로젝트 폴더에서 실행하면 빌드 산출물을 지웁니다.",
            ),
        ),
        NativeCommand(
            "pip_cache_purge",
            "pip cache purge",
            Localized("Empties the pip cache.", "pip 캐시를 비웁니다."),
        ),
        NativeCommand(
            "npm_cache_clean",
            "npm cache clean --force",
            Localized("Empties the npm cache.", "npm 캐시를 비웁니다."),
        ),
        NativeCommand(
            "disk_cleanup",
            "Disk Cleanup (cleanmgr)  ->  Clean up system files",
            Localized(
                "System areas need Windows' own tool (administrator).",
                "시스템 영역은 Windows 기본 도구(관리자)로 정리합니다.",
            ),
        ),
        NativeCommand(
            "storage_sense",
            "Settings  ->  System  ->  Storage  ->  Temporary files",
            Localized(
                "Windows removes these itself through Storage settings.",
                "Windows 저장소 설정에서 직접 정리합니다.",
            ),
        ),
        NativeCommand(
            "dism_component_cleanup",
            "Dism /Online /Cleanup-Image /StartComponentCleanup",
            Localized(
                "Shrinks the component store (administrator).",
                "구성 요소 저장소를 줄입니다(관리자).",
            ),
        ),
        NativeCommand(
            "powercfg_hibernate_off",
            "powercfg /h off",
            Localized(
                "Turns hibernation off and removes hiberfil.sys (administrator).",
                "최대 절전 모드를 끄고 hiberfil.sys를 제거합니다(관리자).",
            ),
        ),
    )
}
