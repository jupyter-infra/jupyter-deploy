"""Centralized exception definitions for jupyter-deploy.

All custom exceptions inherit from JupyterDeployError for consistent error handling
across interfaces (CLI, API, etc.), while also preserving their original exception
types (ValueError, RuntimeError, etc.) for backwards compatibility.
"""

from typing import Any

from jupyter_deploy.enum import ProviderType


class JupyterDeployError(Exception):
    """Base exception for all jupyter-deploy errors."""

    pass


class LookupJupyterDeployError(JupyterDeployError):
    """Base for errors that also subclass a lookup type such as KeyError.

    ``KeyError.__str__`` returns ``repr(args[0])``, which wraps the message in quotes
    when the CLI prints it; this restores the plain message.
    """

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


# ============================================================================
# Manifest and project errors
# ============================================================================


class ManifestNotFoundError(JupyterDeployError, FileNotFoundError):
    """Raised when manifest file is missing or project cannot be found."""

    pass


class CommandNotImplementedError(JupyterDeployError, NotImplementedError):
    """Raised when a command is not found in the project manifest.

    Attributes:
        command_name: The name of the command that was not found
    """

    def __init__(self, command_name: str) -> None:
        self.command_name = command_name
        super().__init__(f"Command '{command_name}' is not implemented in this template.")


class ManifestValueNotDeclaredError(JupyterDeployError, NotImplementedError):
    """Raised when a value a command depends on is not declared in the project manifest.

    Attributes:
        value_name: The name of the value that was not declared
    """

    def __init__(self, value_name: str) -> None:
        self.value_name = value_name
        super().__init__(f"This project's template does not declare the value '{value_name}'.")


class ReadManifestError(JupyterDeployError, OSError):
    """Raised when manifest file cannot be read due to I/O error."""

    pass


class InvalidManifestError(JupyterDeployError, ValueError):
    """Raised when manifest parse or validation fails."""

    pass


class ManifestNotADictError(InvalidManifestError, ValueError):
    """Raised when manifest file doesn't parse as a dictionary."""

    pass


class InvalidCommandGrammarError(InvalidManifestError, ValueError):
    """Raised when a command's flags/conditions/when composition is malformed.

    Attributes:
        violations: The list of grammar violations found.
    """

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        joined = "; ".join(violations)
        super().__init__(f"Invalid command grammar: {joined}")


class InvalidVariablesDotYamlError(JupyterDeployError, ValueError):
    """Raised when variables.yaml file is invalid or malformed."""

    pass


# ============================================================================
# Variable and configuration errors
# ============================================================================


class VariableNotFoundError(LookupJupyterDeployError, KeyError):
    """Raised when a variable name is not found in the project.

    Attributes:
        variable_name: The name of the variable that was not found
    """

    def __init__(self, variable_name: str) -> None:
        self.variable_name = variable_name
        super().__init__(f"Variable '{variable_name}' not found.")


class InvalidVariableTypeError(JupyterDeployError, TypeError):
    """Raised when a value assigned to a variable does not match the type the template declares.

    Subclasses TypeError: callers which catch TypeError around a variable write keep working.

    Attributes:
        variable_name: The name of the variable whose value was rejected
        value: The rejected value, replaced by a placeholder when the variable is sensitive
        details: One line per offending part of the value, e.g. 'Input should be a valid list, got: str'
    """

    def __init__(self, variable_name: str, value: Any, details: list[str]) -> None:
        self.variable_name = variable_name
        self.value = value
        self.details = details
        super().__init__(f"Invalid value for variable '{variable_name}': {value}")


class OutputNotFoundError(LookupJupyterDeployError, KeyError):
    """Raised when an output name is not found in the project.

    Attributes:
        output_name: The name of the output that was not found
    """

    def __init__(self, output_name: str) -> None:
        self.output_name = output_name
        super().__init__(f"Output '{output_name}' not found.")


class ProjectOutputsNotAvailableError(LookupJupyterDeployError, KeyError):
    """Raised when a command needs a project output but the engine reports no outputs at all.

    Nothing is wrong with the template: an empty state produces no outputs, so the usual
    cause is a project that was never deployed, or was destroyed.

    Attributes:
        output_name: The name of the output the command requires
    """

    def __init__(self, output_name: str) -> None:
        self.output_name = output_name
        super().__init__(f"This project reports no outputs; '{output_name}' is required by this command.")


class RequiredOutputNotFoundError(LookupJupyterDeployError, KeyError):
    """Raised when an output that a command depends on is missing from the project outputs.

    Distinct from OutputNotFoundError, which reports a name the user asked for: the name
    here comes from the template. Other outputs did resolve, so the deployed resources
    predate the template revision that declares this one, or the template is inconsistent.

    Attributes:
        output_name: The name of the output that could not be resolved
    """

    def __init__(self, output_name: str) -> None:
        self.output_name = output_name
        super().__init__(f"The project outputs do not include '{output_name}', which this command requires.")


class RequiredOutputTypeError(JupyterDeployError, TypeError):
    """Raised when an output that a command depends on has an unexpected type.

    Attributes:
        output_name: The name of the output whose type did not match
        expected_type: Name of the expected output definition type
        actual_type: Name of the output definition type found instead
    """

    def __init__(self, output_name: str, expected_type: str, actual_type: str) -> None:
        self.output_name = output_name
        self.expected_type = expected_type
        self.actual_type = actual_type
        super().__init__(
            f"Project output '{output_name}' has an unexpected type: expected {expected_type}, got {actual_type}."
        )


class InstructionResultNotFoundError(LookupJupyterDeployError, KeyError):
    """Raised when an instruction-result source-key is not found in prior results.

    Subclasses KeyError for backward-compat with callers that catch KeyError. The runner
    catches this specific type to allow combinator (core.*) instructions to tolerate a
    reference to a `when:`-skipped step's result (which registers no result); every other
    instruction lets it propagate as a hard error, preserving manifest typo detection.

    Attributes:
        source_key: The result source-key that was not found
    """

    def __init__(self, source_key: str, available_keys: list[str] | None = None) -> None:
        self.source_key = source_key
        available = f" Available: {available_keys}" if available_keys is not None else ""
        super().__init__(f"Instruction result '{source_key}' not found in previous results.{available}")


class SecretNotFoundError(JupyterDeployError, RuntimeError):
    """Raised when a secret cannot be restored from the cloud provider.

    Attributes:
        variable_name: The sensitive variable whose secret could not be restored
    """

    def __init__(self, variable_name: str, reason: str) -> None:
        self.variable_name = variable_name
        super().__init__(f"Cannot restore secret for '{variable_name}': {reason}")


class InvalidPresetError(JupyterDeployError, ValueError):
    """Raised when an invalid preset name is provided.

    Attributes:
        preset_name: The invalid preset name provided
        valid_presets: List of valid preset names for this template
    """

    def __init__(self, preset_name: str, valid_presets: list[str]) -> None:
        self.preset_name = preset_name
        self.valid_presets = valid_presets
        super().__init__(f"Invalid preset: '{preset_name}'")


class InvalidServiceError(JupyterDeployError, ValueError):
    """Raised when an invalid service name is provided.

    Attributes:
        service_name: The invalid service name provided
        valid_services: List of valid service names
    """

    def __init__(self, service_name: str, valid_services: list[str]) -> None:
        self.service_name = service_name
        self.valid_services = valid_services
        super().__init__(f"Invalid service: '{service_name}'")


class InvalidProjectPathError(JupyterDeployError, ValueError):
    """Raised when an invalid project path is provided."""

    pass


class UrlNotAvailableError(JupyterDeployError, ValueError):
    """Raised when URL is not available or empty."""

    pass


class UrlNotSecureError(JupyterDeployError, ValueError):
    """Raised when URL is not HTTPS."""

    def __init__(self, message: str, url: str) -> None:
        self.url = url
        super().__init__(message)


class OpenWebBrowserError(JupyterDeployError, RuntimeError):
    """Raised when opening URL in web browser fails."""

    def __init__(self, message: str, url: str) -> None:
        self.url = url
        super().__init__(message)


class OptionalParameterNotSupportedError(JupyterDeployError, ValueError):
    """Raised when an optional CLI parameter needs a capability the template does not declare.

    The command itself is supported; only the parameter is not. Raising this instead of letting
    the missing manifest command surface as :class:`CommandNotImplementedError` keeps the error
    from disowning the whole command -- `jd open --server-name` on a single-app template needs
    ``open.server``, but plain `jd open` works.

    Attributes:
        parameter_name: The CLI parameter that is not supported, e.g. '--server-name'
        requirement: What does support it, e.g. 'multi-app templates'
    """

    def __init__(self, parameter_name: str, requirement: str) -> None:
        self.parameter_name = parameter_name
        self.requirement = requirement
        super().__init__(f"{parameter_name} is only supported for {requirement}.")


class ConfigurationError(JupyterDeployError, RuntimeError):
    """Base exception for configuration errors."""

    def __init__(self, message: str, hint: str | None = None) -> None:
        self.hint = hint
        super().__init__(message)


class ReadConfigurationError(ConfigurationError, RuntimeError):
    """Raised when reading or parsing the file that captured the results of a config command fails.

    Attributes:
        file_path: Path to the configuration file that failed to read
    """

    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        super().__init__(f"Failed to read or parse file at: {file_path}")


class WriteConfigurationError(ConfigurationError, RuntimeError):
    """Raised when writing the results of a config command to disk fails.

    Attributes:
        file_path: Path to the configuration file that failed to write
    """

    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        super().__init__(f"Failed to write configuration to: {file_path}")


# ============================================================================
# Supervised execution errors
# ============================================================================


class SupervisedExecutionError(JupyterDeployError, Exception):
    """Raised when a supervised command execution fails.

    These errors generate history logs that can be viewed with 'jd history show'.

    Attributes:
        command: The command that failed (e.g., "config", "up", "down")
        retcode: The non-zero return code from the failed command
    """

    def __init__(self, command: str, retcode: int, message: str) -> None:
        self.command = command
        self.retcode = retcode
        super().__init__(message)


class LocalStateNotPersistedError(SupervisedExecutionError):
    """Raised when a supervised apply fails while the engine state is still local.

    The remote backend is configured only after a successful first apply, so a failure
    before that leaves the state on local disk only. On an ephemeral runner (CI,
    sandbox) that state — and any cloud resources it tracks — is lost when the process
    exits. The caller is expected to catch this, push the project to the store (which
    migrates the local state to the remote backend), then re-raise `original_error`.

    This is a control-flow signal carrying the underlying apply failure: the caller
    surfaces `original_error` (the genuine error) once the rescue push is done.
    Subclassing SupervisedExecutionError is defense-in-depth — if a caller forgets to
    unwrap, the original command and exit code are still available for a graceful exit.

    Attributes:
        original_error: The underlying apply failure to surface after the rescue push.
    """

    def __init__(self, original_error: SupervisedExecutionError) -> None:
        self.original_error = original_error
        super().__init__(original_error.command, original_error.retcode, str(original_error))


# ============================================================================
# Instruction execution errors
# ============================================================================


class InstructionError(JupyterDeployError, RuntimeError):
    """Base exception for instruction execution errors."""

    pass


class InvalidProviderCredentialsError(InstructionError, RuntimeError):
    """Raised when provider credentials are missing or invalid.

    Attributes:
        provider_name: Cloud provider type
        original_message: Original error message from the provider SDK
    """

    def __init__(self, provider_name: ProviderType, original_message: str) -> None:
        self.provider_name = provider_name
        self.original_message = original_message
        super().__init__(f"Invalid or missing {provider_name.value} credentials")


class ProviderPermissionError(InstructionError, RuntimeError):
    """Raised when operation is denied due to insufficient permissions.

    Attributes:
        provider_name: Cloud provider type
        operation: The operation that was attempted (e.g., 'ec2:StartInstance')
        original_message: Original error message from the provider SDK
    """

    def __init__(self, provider_name: ProviderType, operation: str | None, original_message: str) -> None:
        self.provider_name = provider_name
        self.operation = operation
        self.original_message = original_message
        if operation:
            super().__init__(f"Permission error for {provider_name.value} operation: {operation}")
        else:
            super().__init__(f"Permission error for {provider_name.value} operation")


class TransientProviderError(InstructionError, RuntimeError):
    """Raised when a provider call fails for a reason that may succeed on retry.

    Network blips, throttling and provider-side 5xx responses, as opposed to a permanent fault
    such as expired credentials or a missing resource. The client proxy decides whether to keep
    running from the exit code of ``jd proxy connect-info``, and this error type is what that code
    is derived from: raising it makes the command exit ``RETRYABLE_EXIT_CODE``, on which the proxy
    keeps serving with its last-good credential and retries, rather than shutting down.

    Attributes:
        provider_name: Cloud provider type
        operation: The operation that was attempted (e.g., 'ec2:DescribeInstances')
        original_message: Original error message from the provider SDK
    """

    def __init__(self, provider_name: ProviderType, operation: str | None, original_message: str) -> None:
        self.provider_name = provider_name
        self.operation = operation
        self.original_message = original_message
        if operation:
            super().__init__(f"Transient {provider_name.value} error for operation: {operation}")
        else:
            super().__init__(f"Transient {provider_name.value} error")


class UnsupportedProviderRegionError(JupyterDeployError, NotImplementedError):
    """Raised when the provider region or partition is not supported.

    Attributes:
        region_or_location: The unsupported region or partition identifier
        hint: Optional hint for resolving the error
    """

    def __init__(self, region_or_location: str, hint: str | None = None) -> None:
        self.region_or_location = region_or_location
        self.hint = hint
        super().__init__(f"Unsupported provider region or location: {region_or_location}")


class InteractiveSessionError(InstructionError, RuntimeError):
    """Raised when an interactive session fails."""

    pass


class InteractiveSessionTimeoutError(InteractiveSessionError, TimeoutError):
    """Raised when an interactive session times out."""

    pass


class UnreachableHostError(InstructionError, ConnectionError):
    """Raised when host cannot be reached (e.g., SSM agent offline).

    Attributes:
        hint: Optional helpful hint for resolving the error
    """

    def __init__(self, message: str, hint: str | None = None) -> None:
        self.hint = hint
        super().__init__(message)


class IncompatibleHostStateError(InstructionError, RuntimeError):
    """Raised when host is in wrong state for the requested operation.

    Attributes:
        hint: Optional helpful hint for resolving the error
    """

    def __init__(self, message: str, hint: str | None = None) -> None:
        self.hint = hint
        super().__init__(message)


class HostCommandInstructionError(InstructionError, RuntimeError):
    """Raised when a command execution fails on a host.

    Attributes:
        retcode: The exit code from the command
        stdout: Standard output content from the command
        stderr: Standard error content from the command
    """

    def __init__(self, message: str, retcode: int, stdout: str, stderr: str) -> None:
        self.retcode = retcode
        self.stdout = stdout
        self.stderr = stderr
        super().__init__(message)


class ResourceNameRequiredError(JupyterDeployError, ValueError):
    """Raised when a resource name is required but not provided.

    Attributes:
        resource_type: The type of resource (e.g., 'host', 'server')
        list_command: The CLI command to list available resources
        parameter_name: The CLI parameter that selects one, e.g. '--name'
    """

    def __init__(self, resource_type: str, list_command: str, parameter_name: str = "--name") -> None:
        self.resource_type = resource_type
        self.list_command = list_command
        self.parameter_name = parameter_name
        # Say why the command cannot proceed and how to fix it in one line: the command works
        # unqualified on a single-resource project, so the count is the part the user is
        # missing. Discovering the names is the CLI's hint, built from list_command.
        super().__init__(
            f"This project has multiple {resource_type}s: "
            f"specify which one with {parameter_name} <{resource_type}-name>."
        )


class ComponentNotFoundError(JupyterDeployError, ValueError):
    """Raised when a component name is not found in the manifest.

    Attributes:
        component_name: The name that was looked up
        valid_components: List of valid component names
    """

    def __init__(self, component_name: str, valid_components: list[str]) -> None:
        self.component_name = component_name
        self.valid_components = valid_components
        super().__init__(f"Component '{component_name}' not found.")


class ImageNotFoundError(JupyterDeployError, ValueError):
    """Raised when an image name is not found in the manifest.

    Attributes:
        image_name: The name that was looked up
        valid_images: List of valid image names
    """

    def __init__(self, image_name: str, valid_images: list[str]) -> None:
        self.image_name = image_name
        self.valid_images = valid_images
        super().__init__(f"Image '{image_name}' not found.")


class ImageTagNotFoundError(JupyterDeployError, ValueError):
    """Raised when an image tag does not exist in the repository.

    Attributes:
        image_name: The image name
        tag: The tag that was looked up
    """

    def __init__(self, image_name: str, tag: str) -> None:
        self.image_name = image_name
        self.tag = tag
        super().__init__(f"Tag '{tag}' not found for image '{image_name}'.")


class ImageNotProvisionedError(JupyterDeployError, ValueError):
    """Raised when the manifest declares an image that this deployment does not build.

    Attributes:
        image_name: The image name
        enabled_by: The template variable that makes the deployment build it, when the manifest names one
        enabled: That variable's configured value, when known; True means it is set but not applied yet
        enabled_hint: The instruction that builds it, when the manifest names no variable but describes that
    """

    def __init__(
        self, image_name: str, enabled_by: str | None, enabled: bool | None = None, enabled_hint: str | None = None
    ) -> None:
        self.image_name = image_name
        self.enabled_by = enabled_by
        self.enabled = enabled
        self.enabled_hint = enabled_hint
        super().__init__(f"Image '{image_name}' is not built in this deployment.")


class InvalidComponentVerbError(JupyterDeployError, ValueError):
    """Raised when a verb is not valid for the component's type.

    Attributes:
        component_name: The component name
        verb: The verb that was attempted
        component_type: The component type (e.g., Deployment, CronJob)
        valid_verbs: List of valid verbs for this component
    """

    def __init__(self, component_name: str, verb: str, component_type: str, valid_verbs: list[str]) -> None:
        self.component_name = component_name
        self.verb = verb
        self.component_type = component_type
        self.valid_verbs = valid_verbs
        super().__init__(f"'{verb}' is not supported for {component_type} component '{component_name}'.")


class VolumeNotFoundError(JupyterDeployError, ValueError):
    """Raised when a volume name is not one this deployment mounts.

    A handler-layer error, like `ImageNotFoundError` and `ComponentNotFoundError`: the user named
    something the declaration does not have, so the answer is the list of names that ARE valid. That
    is why it is not `ResourceNotFoundError`, which is an `InstructionError` for a resource a provider
    API could not find and carries no list.

    Attributes:
        volume_name: The name that was looked up
        valid_volumes: The identities this deployment does mount
    """

    def __init__(self, volume_name: str, valid_volumes: list[str]) -> None:
        self.volume_name = volume_name
        self.valid_volumes = valid_volumes
        super().__init__(f"Volume '{volume_name}' not found.")


class VolumeNotBackupableError(JupyterDeployError, ValueError):
    """Raised when a volume exists but taking a backup of it is not something that can happen.

    Deliberately not an `IncompatibleHostStateError`: nothing about the host is wrong, and no retry,
    permission grant, or state change makes the answer different.

    Two independent causes, kept apart because the remedy differs: a volume the deployment only
    *references* is the operator's to back up by whatever means created it, while a storage kind for which
    the template declares no backup mechanism has nothing to be done at all.

    Attributes:
        volume_name: The volume that was asked for
        reason: Why no backup can be taken, phrased for the user
        volume_class: The class of storage, when the template declared one
        hint: What to do instead
    """

    def __init__(self, volume_name: str, reason: str, volume_class: str = "", hint: str | None = None) -> None:
        self.volume_name = volume_name
        self.reason = reason
        self.volume_class = volume_class
        self.hint = hint
        super().__init__(f"Volume '{volume_name}' cannot be backed up: {reason}.")


class BackupsNotReadyError(JupyterDeployError, ValueError):
    """Raised when volumes are about to be replaced and their backups cannot be shown to hold all the data.

    A refusal BEFORE the plan, which is the only place this can be caught in time. Replacing a volume from
    a backup that predates the last write succeeds -- the apply reports success, the app comes back, and the
    work done since the backup is simply gone. There is nothing to notice and nothing to roll back, so the
    check has to happen while the operation can still be declined.

    Deliberately not a warning. The alternative to refusing is completing an operation whose outcome the
    user did not ask for and cannot undo.

    Attributes:
        reason: What could not be established, phrased for the user
        volume_names: The volumes the answer applies to, when the reason is per-volume
        hint: The commands that make the answer yes
    """

    def __init__(self, reason: str, volume_names: list[str] | None = None, hint: str | None = None) -> None:
        self.reason = reason
        self.volume_names = volume_names or []
        self.hint = hint
        super().__init__(f"Volume backups are not ready to restore from: {reason}.")


class ResourcePollTimeoutError(JupyterDeployError, TimeoutError):
    """Raised when a provider operation did not reach its expected state within the time allowed.

    The operation is NOT cancelled: the provider carries on, so this says "stopped watching", never
    "failed". That distinction is the whole reason it is typed -- a bare `TimeoutError` is not a
    `JupyterDeployError`, so it escaped the CLI's error handling and surfaced as a traceback, which reads
    as data lost when nothing is.

    Attributes:
        resource_kind: What was being waited on (e.g. 'volume backup')
        resource_name: Its provider id
        state: The last state observed, so the user knows how far it got
        hint: How to check on it and what to do next
    """

    def __init__(self, resource_kind: str, resource_name: str, state: str, hint: str | None = None) -> None:
        self.resource_kind = resource_kind
        self.resource_name = resource_name
        self.state = state
        self.hint = hint
        super().__init__(
            f"Stopped waiting for {resource_kind} '{resource_name}' to be ready, latest state: '{state}'. "
        )


class ResourceNotFoundError(InstructionError, RuntimeError):
    """Raised when a provider resource is not found (e.g., node, pod, deployment).

    Attributes:
        resource_kind: The kind of resource (e.g., 'node', 'pod', 'workspace')
        resource_name: The name that was looked up
        original_message: Original error message from the provider SDK
        scope: Optional namespace or scope where the resource was looked up
    """

    def __init__(self, resource_kind: str, resource_name: str, original_message: str, scope: str | None = None) -> None:
        self.resource_kind = resource_kind
        self.resource_name = resource_name
        self.original_message = original_message
        self.scope = scope
        msg = f"{resource_kind} '{resource_name}' not found"
        if scope:
            msg += f" in '{scope}'"
        super().__init__(msg)


class InvalidKubernetesClusterTargetError(InstructionError, RuntimeError):
    """Raised when a kubectl/helm subprocess would act on the wrong cluster.

    The active kubeconfig context does not match the deployment's expected cluster
    config, so the operation is refused to avoid mutating an unintended cluster.

    Attributes:
        current_context: The active kubectl context name (empty if unreadable)
        expected_cluster_config: The value the active context must match (e.g. cluster ARN)
    """

    def __init__(self, current_context: str, expected_cluster_config: str) -> None:
        self.current_context = current_context
        self.expected_cluster_config = expected_cluster_config
        super().__init__(
            f"Invalid kubectl context: '{current_context}' does not match the project's "
            f"cluster '{expected_cluster_config}'."
        )


class InstructionNotFoundError(InstructionError, RuntimeError):
    """Raised when an instruction cannot be found or is not implemented."""

    pass


class InvalidInstructionArgumentError(InstructionError, ValueError):
    """Raised when an instruction argument is invalid or missing."""

    pass


class InvalidInstructionResultError(InstructionError, ValueError):
    """Raised when an instruction result is invalid or cannot be resolved."""

    pass


# ============================================================================
# Tool and requirement errors
# ============================================================================


class ToolRequiredError(JupyterDeployError, RuntimeError):
    """Raised when a required tool is not installed or has an incorrect version.

    Attributes:
        tool_name: Name of the required tool
        installation_url: Optional URL with installation instructions
        error_msg: Optional detailed error message from the check
    """

    def __init__(
        self,
        tool_name: str,
        installation_url: str | None = None,
        error_msg: str | None = None,
    ) -> None:
        self.tool_name = tool_name
        self.installation_url = installation_url
        self.error_msg = error_msg
        super().__init__(f"This operation requires {tool_name} to be installed in your system.")


class ProxyNotInstalledError(JupyterDeployError, RuntimeError):
    """Raised when the local client-proxy console script is not installed.

    The proxy ships in an optional install (``jupyter-deploy[proxy]``); the CLI only shells
    out to its console script, so this surfaces when that script is absent from PATH. The
    install hint is a presentation concern owned by the CLI error handler.

    Attributes:
        console_script: The console-script name that could not be found.
    """

    def __init__(self, console_script: str) -> None:
        self.console_script = console_script
        super().__init__(f"'{console_script}' is not installed.")


class NoProxyFoundError(JupyterDeployError, RuntimeError):
    """Raised when no confirmed running proxy is found for the requested target.

    A proxy counts only when its process identity is confirmed: the status file must exist
    (a clean shutdown deletes it) and the live PID's creation time must match the recorded
    one. A dead PID, a recycled/foreign PID, or an unverifiable record all read as "no proxy".
    """

    def __init__(self, message: str = "No running proxy found for this project.") -> None:
        super().__init__(message)


class ProxyStartError(JupyterDeployError, RuntimeError):
    """Raised when a detached proxy fails to come up (exits early or never binds).

    Attributes:
        log_dir: Directory holding the failed proxy's console + rotating logs, if known.
    """

    def __init__(self, message: str, log_dir: str | None = None) -> None:
        self.log_dir = log_dir
        super().__init__(message)


class ProxySessionNotFoundError(JupyterDeployError, LookupError):
    """Raised when a proxy session cannot be found for the project.

    Attributes:
        session_id: The session asked for, or None when the project has no session at all.
    """

    def __init__(self, session_id: str | None = None) -> None:
        self.session_id = session_id
        if session_id is None:
            super().__init__("No proxy session found for this project.")
        else:
            super().__init__(f"Proxy session '{session_id}' not found for this project.")


class ProxyAlreadyRunningError(JupyterDeployError, RuntimeError):
    """Raised by ``jd proxy start`` when a confirmed proxy is already running for the project.

    ``jd proxy start`` is an explicit start and never clobbers a live proxy (another terminal or
    browser tab may be using it); the user stops it first or opens a tab against it. (``jd open``
    owns the lifecycle and replaces instead — it does not raise this.)

    Attributes:
        pid: PID of the running proxy.
        port: Loopback port it is listening on, if known.
    """

    def __init__(self, pid: int, port: int | None = None) -> None:
        self.pid = pid
        self.port = port
        where = f" on http://127.0.0.1:{port}" if port else ""
        super().__init__(f"A proxy is already running for this project (pid {pid}){where}.")


class ProxyIdentityUnconfirmedError(JupyterDeployError, RuntimeError):
    """Raised by ``jd proxy stop`` when a live proxy record's identity cannot be confirmed.

    The recorded PID is alive but its creation time does not match (or cannot be read) — likely
    a recycled/foreign PID, or a status file predating the identity field. We refuse to signal
    it (killing a reused PID could terminate an unrelated process), so stop surfaces this rather
    than silently doing nothing or risking the wrong process.

    Attributes:
        log_dirs: Directories of the unconfirmed proxy record(s), for manual cleanup.
    """

    def __init__(self, log_dirs: list[str] | None = None) -> None:
        self.log_dirs = log_dirs or []
        super().__init__(
            "Found a running proxy record, but could not confirm the process is this project's "
            "proxy (its PID may have been recycled)."
        )


# ============================================================================
# Resource management errors
# ============================================================================


class DownAutoApproveRequiredError(JupyterDeployError, ValueError):
    """Raised when auto-approve is required but not provided.

    Attributes:
        persisting_resources: List of resources that would persist after down
    """

    def __init__(self, persisting_resources: list[str]) -> None:
        self.persisting_resources = persisting_resources
        super().__init__(
            "Auto-approve is required when there are persisting resources. Pass --answer-yes or -y to proceed."
        )


# ============================================================================
# History and logging errors
# ============================================================================


class LogNotFoundError(JupyterDeployError, ValueError):
    """Raised when a command execution log cannot be found."""

    pass


class LogCleanupError(JupyterDeployError, Exception):
    """Raised when log cleanup fails."""

    pass


# ============================================================================
# Project store errors
# ============================================================================


class InvalidStoreTypeError(JupyterDeployError, ValueError):
    """Raised when a manifest declares an unrecognized project store type.

    Attributes:
        store_type: The invalid store type string
        valid_store_types: List of valid store type values
    """

    def __init__(self, store_type: str, valid_store_types: list[str]) -> None:
        self.store_type = store_type
        self.valid_store_types = valid_store_types
        super().__init__(f"Invalid store type: '{store_type}'")


class StoreTypeNotSpecifiedError(JupyterDeployError, ValueError):
    """Raised when a command needs a store type, none was passed, and none is preferred.

    Attributes:
        valid_store_types: List of valid store type values
    """

    def __init__(self, valid_store_types: list[str]) -> None:
        self.valid_store_types = valid_store_types
        super().__init__("No store type specified.")


class ProjectStoreNotFoundError(JupyterDeployError, RuntimeError):
    """Raised when no project store is found.

    Attributes:
        hint: Optional hint for resolving the error
    """

    def __init__(self, message: str = "", hint: str | None = None) -> None:
        self.hint = hint
        super().__init__(message)


class ProjectStoreAccessConfigurationError(JupyterDeployError, RuntimeError):
    """Raised when configuring engine access to the project store fails.

    For example, in the case of terraform, when either writing backend.tf
    or running terraform init -migrate-state fails.
    """

    pass


class ProjectStoreReadError(JupyterDeployError, RuntimeError):
    """Raised when reading from the project store fails (e.g., AccessDenied on remote state).

    Attributes:
        hint: Actionable hint for the user
        store_type: The store type (if available)
        store_id: The store ID (if available)
    """

    def __init__(
        self, message: str, hint: str | None = None, store_type: str | None = None, store_id: str | None = None
    ) -> None:
        self.hint = hint
        self.store_type = store_type
        self.store_id = store_id
        super().__init__(message)


class ProjectNotFoundInStoreError(JupyterDeployError, RuntimeError):
    """Raised when a project is not found in the remote store.

    Attributes:
        project_id: The project ID that was not found
        store_type: The store type that was queried (if available)
        store_id: The store ID that was queried (if available)
    """

    def __init__(self, project_id: str, store_type: str | None = None, store_id: str | None = None) -> None:
        self.project_id = project_id
        self.store_type = store_type
        self.store_id = store_id
        super().__init__(f"Project '{project_id}' not found in the store.")


class ProjectIdNotAvailableError(JupyterDeployError, RuntimeError):
    """Raised when the project ID cannot be resolved from deployment outputs.

    Attributes:
        hint: Optional hint for resolving the error
    """

    def __init__(self, message: str, hint: str | None = None) -> None:
        self.hint = hint
        super().__init__(message)


# ============================================================================
# Preferences errors
# ============================================================================


class TemplateNotFoundError(JupyterDeployError, ValueError):
    """Raised when no installed package provides the requested template.

    Attributes:
        template_name: The full name that was requested
        engine: The engine the lookup was scoped to
        installed: Full names of the templates installed for that engine
        suggested_package: Distribution that conventionally provides the template, if one is known
    """

    def __init__(
        self,
        template_name: str,
        engine: str,
        installed: list[str],
        suggested_package: str | None = None,
    ) -> None:
        self.template_name = template_name
        self.engine = engine
        self.installed = installed
        self.suggested_package = suggested_package
        super().__init__(f"Template '{template_name}' is not installed for engine '{engine}'.")


class InvalidTemplateNameError(JupyterDeployError, ValueError):
    """Raised when a full template name is not of the form <provider>:<infrastructure>:<template>.

    Attributes:
        template_name: The invalid template name
    """

    def __init__(self, template_name: str) -> None:
        self.template_name = template_name
        super().__init__(f"Invalid template name: '{template_name}'")


class ReadPreferencesError(JupyterDeployError, RuntimeError):
    """Raised when the preferences file exists but cannot be read or parsed.

    Attributes:
        file_path: Path of the preferences file
    """

    def __init__(self, file_path: str, error_msg: str) -> None:
        self.file_path = file_path
        self.error_msg = error_msg
        super().__init__(f"Cannot read the preferences file at '{file_path}'.")
