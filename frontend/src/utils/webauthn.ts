import { browserSupportsWebAuthn } from "@simplewebauthn/browser";

export function isWebAuthnSupported(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return browserSupportsWebAuthn();
  } catch {
    return false;
  }
}

export function formatWebAuthnError(error: unknown): string {
  if (error && typeof error === "object" && "name" in error) {
    const err = error as { name?: string; message?: string };
    switch (err.name) {
      case "NotAllowedError":
        return "Authentication was cancelled or timed out on your device.";
      case "InvalidStateError":
        return "This passkey is already registered for your account.";
      case "SecurityError":
        return "Passkeys require HTTPS (or localhost) and a matching domain.";
      case "NotSupportedError":
        return "Your browser or device does not support the requested passkey capability.";
      case "AbortError":
        return "The passkey operation was interrupted. Please try again.";
      default:
        if (typeof err.message === "string" && err.message.trim()) {
          return err.message;
        }
    }
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message;
  }
  return "Passkey operation failed. Please try again.";
}
