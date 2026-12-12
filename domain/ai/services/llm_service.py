from abc import ABC, abstractmethod
from typing import AsyncIterator, Dict, Optional
from domain.ai.value_objects.prompt import Prompt
from domain.ai.value_objects.token_usage import TokenUsage


# 单次调用的输出上限默认值。
#
# 历史坑：这里原来是 120000，而且 __post_init__ 用的是 max(...)，等于把默认值当成
# **下限**，任何调用方传 max_tokens=2048 都会被悄悄抬到 120000。结果是所有请求
# 都在向供应商索要 12 万输出 token，既无意义又容易把调用拖到客户端超时
# （2026-12-12 第 1129 章审校就是这样连超 3 次、累计 902 秒后判失败）。
#
# 实测需求上限：continuous_planning 的精确计算封顶 12000（见
# _calculate_precise_max_tokens），章节正文约 3500 token，其余调用在 512~8192。
# 取 16000 留出余量，同时作为硬上限。
DEFAULT_MAX_OUTPUT_TOKENS = 16000

# 允许调用方请求的最小输出额度，防止传 0/负数之类的退化值。
MIN_OUTPUT_TOKENS = 256


class GenerationConfig:
    """生成配置"""
    def __init__(
        self,
        model: str = "",
        max_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        temperature: float = 1.0,
        response_format: Optional[Dict] = None,
        model_role: Optional[str] = None,
    ):
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.response_format = response_format
        # 多角色端点路由：'main'（默认）| 'cheap'（批量/轻量）| 'knowledge'（结构化抽取）。
        # None = 主力模型；未配置分角色档案时运行时自动回退主力（见 resolve_role_profile）
        self.model_role = model_role
        self.__post_init__()

    def __post_init__(self):
        """验证配置参数"""
        if not (0.0 <= self.temperature <= 2.0):
            raise ValueError("Temperature must be between 0.0 and 2.0")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens must be greater than 0")
        # 夹在 [MIN_OUTPUT_TOKENS, DEFAULT_MAX_OUTPUT_TOKENS]：默认值是**上限**而不是
        # 下限，否则调用方传小值会被无声抬高（见文件顶部说明）。
        self.max_tokens = min(max(int(self.max_tokens), MIN_OUTPUT_TOKENS), DEFAULT_MAX_OUTPUT_TOKENS)


class GenerationResult:
    """生成结果"""
    def __init__(self, content: str, token_usage: TokenUsage):
        self.content = content
        self.token_usage = token_usage
        self.__post_init__()

    def __post_init__(self):
        """验证结果参数"""
        if not self.content or not self.content.strip():
            raise ValueError("Content cannot be empty")


class LLMService(ABC):
    """LLM 服务接口（领域服务）"""

    @abstractmethod
    async def generate(
        self,
        prompt: Prompt,
        config: GenerationConfig
    ) -> GenerationResult:
        """生成内容"""
        pass

    @abstractmethod
    async def stream_generate(
        self,
        prompt: Prompt,
        config: GenerationConfig
    ) -> AsyncIterator[str]:
        """流式生成内容"""
        pass
