"""Ollama provider implementation.

Ollama enables 100% local AI execution with no costs and complete privacy.
No internet connection required - perfect for sensitive enterprise environments.
"""
from typing import Optional
from .base import AIProvider, AIProviderError


THINKING_MODES = ('auto', 'disabled', 'enabled')


def validate_thinking_mode(mode: str) -> str:
    if mode not in THINKING_MODES:
        raise AIProviderError("Invalid Ollama thinking mode; expected auto, disabled or enabled")
    return mode


class OllamaThinkingLimitError(AIProviderError):
    """The model exhausted its generation budget while reasoning."""


def ollama_headers(api_key: str = "") -> dict:
    """Authenticate protected Ollama gateways without requiring a key locally."""
    if not isinstance(api_key, str) or len(api_key) > 512 or '\r' in api_key or '\n' in api_key:
        raise AIProviderError("Invalid Ollama API key")
    headers = {'Content-Type': 'application/json'}
    if api_key.strip():
        headers['Authorization'] = f'Bearer {api_key.strip()}'
    return headers


class OllamaProvider(AIProvider):
    """Ollama provider for local AI execution."""
    
    NAME = "ollama"
    REQUIRES_API_KEY = False
    DEFAULT_URL = "http://localhost:11434"
    
    def __init__(self, api_key: str = "", model: str = "", base_url: str = "",
                 thinking_mode: str = 'auto'):
        """Initialize Ollama provider.
        
        Args:
            api_key: Optional Bearer token for an authenticated Ollama gateway
            model: Model name (user must select from loaded models)
            base_url: Ollama server URL (default: http://localhost:11434)
            thinking_mode: auto, disabled or enabled
        """
        super().__init__(api_key, model, base_url)
        self.thinking_mode = validate_thinking_mode(thinking_mode)
        self._model_info = None
        # Use default URL if not provided
        if not self.base_url:
            self.base_url = self.DEFAULT_URL
    
    def _thinking_option(self, mode: str):
        # Automatic preserves the server's model-specific default.
        if mode == 'auto':
            return None

        # Older servers and gateways may not provide thinking metadata.
        if self._model_info is None:
            try:
                info = self._make_request(
                    f"{self.base_url.rstrip('/')}/api/show",
                    {'model': self.model}, ollama_headers(self.api_key),
                    timeout=5, max_retries=0,
                )
            except AIProviderError:
                info = {}
            self._model_info = info if isinstance(info, dict) else {}

        metadata = self._model_info.get('thinking')
        values = metadata.get('values') if isinstance(metadata, dict) else None
        capabilities = self._model_info.get('capabilities')
        if isinstance(values, list) and values:
            unsupported = all(value is False for value in values)
        else:
            unsupported = isinstance(capabilities, list) and 'thinking' not in capabilities
        # Keep non-thinking models usable even if the user switches models
        # while an explicit thinking preference is saved.
        if unsupported:
            return None

        if mode == 'disabled':
            # Models with mandatory reasoning use their minimum supported level.
            if isinstance(values, list) and 'low' in values and False not in values:
                return 'low'
            return False

        if isinstance(values, list) and True not in values:
            levels = [value for value in values if isinstance(value, str)]
            if levels:
                default = metadata.get('default')
                return default if default in levels else levels[0]
        return True

    def generate(self, system_prompt: str, user_message: str,
                 max_tokens: int = 200, *, thinking_mode: Optional[str] = None) -> Optional[str]:
        """Generate a response using local Ollama server.
        
        Args:
            system_prompt: System instructions
            user_message: User message to process
            max_tokens: Maximum response length (maps to num_predict)
            thinking_mode: Optional per-request override of the saved preference
            
        Returns:
            Generated text or None if failed
            
        Raises:
            AIProviderError: If Ollama server is unreachable
        """
        url = f"{self.base_url.rstrip('/')}/api/chat"
        
        payload = {
            'model': self.model,
            'messages': [
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_message},
            ],
            'stream': False,
            'options': {
                'num_predict': max_tokens,
                'temperature': 0.3,
            }
        }
        
        mode = self.thinking_mode if thinking_mode is None else validate_thinking_mode(thinking_mode)
        thinking = self._thinking_option(mode)
        if thinking is not None:
            payload['think'] = thinking

        headers = ollama_headers(self.api_key)
        
        # Cloud models (e.g., kimi-k2.5:cloud, minimax-m2.7:cloud) need longer timeout
        # because requests go through: ProxMenux -> Ollama -> Cloud Provider -> back
        # Local models also need generous timeout for slower hardware (e.g., low-end CPUs,
        # no GPU acceleration, larger models like 8B parameters)
        is_cloud_model = ':cloud' in self.model.lower()
        timeout = 120 if is_cloud_model else 90  # 2 minutes for cloud, 90s for local
        
        try:
            result = self._make_request(url, payload, headers, timeout=timeout)
        except AIProviderError as e:
            if "Connection" in str(e) or "refused" in str(e).lower():
                raise AIProviderError(
                    f"Cannot connect to Ollama at {self.base_url}. "
                    "Make sure Ollama is running (ollama serve)"
                )
            raise
        
        message = result.get('message', {}) if isinstance(result, dict) else None
        if not isinstance(message, dict) or not isinstance(message.get('content', ''), str):
            raise AIProviderError("Unexpected Ollama response format")
        content = message.get('content', '').strip()
        if not content and message.get('thinking'):
            if result.get('done_reason') == 'length':
                raise OllamaThinkingLimitError(
                    "Ollama reached the generation limit during thinking. "
                    "Disable thinking or use a model with less reasoning."
                )
            raise AIProviderError("Ollama returned thinking but no final response")
        return content

    def _generate_connection_test(self) -> Optional[str]:
        prompt = "You are a test assistant. Respond with exactly: CONNECTION_OK"
        try:
            return self.generate(prompt, "Test connection", max_tokens=50, thinking_mode='disabled')
        except OllamaThinkingLimitError:
            # Mandatory reasoning models may need a larger, bounded budget.
            return self.generate(prompt, "Test connection", max_tokens=1024, thinking_mode='disabled')
    
    def test_connection(self):
        """Test connection to Ollama server.
        
        Also checks if the specified model is available.
        """
        import json
        import urllib.request
        import urllib.error
        
        # First check if server is running
        try:
            url = f"{self.base_url.rstrip('/')}/api/tags"
            headers = {'User-Agent': 'ProxMenux/1.0', **ollama_headers(self.api_key)}
            req = urllib.request.Request(url, method='GET', headers=headers)
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                
                # Get full model names (with tags) for comparison
                full_model_names = [m.get('name', '') for m in data.get('models', [])]
                # Also get base names (without tags) for fallback matching
                base_model_names = [name.split(':')[0] for name in full_model_names]
                
                # Check if the requested model matches any available model
                # Match by: exact name, base name, or requested model without tag
                requested_base = self.model.split(':')[0] if ':' in self.model else self.model
                
                model_found = (
                    self.model in full_model_names or  # Exact match (e.g., "llama3.2:latest")
                    self.model in base_model_names or  # Base name match (e.g., "llama3.2")
                    requested_base in base_model_names  # Requested base matches available base
                )
                
                if not model_found:
                    display_models = full_model_names[:5] if full_model_names else ['none']
                    return {
                        'success': False,
                        'message': f"Model '{self.model}' not found. Available: {', '.join(display_models)}{'...' if len(full_model_names) > 5 else ''}",
                        'model': self.model
                    }
        except urllib.error.HTTPError as error:
            message = (
                f"HTTP {error.code}: Ollama authentication failed. Check the optional API key."
                if error.code in (401, 403)
                else f"HTTP {error.code}: Ollama request failed"
            )
            return {'success': False, 'message': message, 'model': self.model}
        except urllib.error.URLError:
            return {
                'success': False,
                'message': f"Cannot connect to Ollama at {self.base_url}. Make sure Ollama is running.",
                'model': self.model
            }
        except Exception as e:
            return {
                'success': False,
                'message': f"Error checking Ollama: {str(e)}",
                'model': self.model
            }
        
        # If server is up and model exists, do the actual test
        # For cloud models, we skip the full test (which sends a message)
        # because it would take too long. The model availability check above is sufficient.
        is_cloud_model = ':cloud' in self.model.lower()
        if is_cloud_model:
            return {
                'success': True,
                'message': f"Cloud model '{self.model}' is available via Ollama",
                'model': self.model
            }
        
        return super().test_connection()
