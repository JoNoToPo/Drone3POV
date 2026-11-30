"""Every user-facing message the API returns, kept in one place."""

# Auth
EMAIL_INVALID = "Enter a valid email address."
PASSWORD_LENGTH = "Password must be between 3 and 72 characters."
EMAIL_TAKEN = "An account with that email already exists."
LOGIN_FAILED = "Email or password is incorrect."
NOT_LOGGED_IN = "Log in to use this service."
SESSION_EXPIRED = "Your session has expired. Log in again."
TOKEN_INVALID = "Your login is not valid. Log in again."
ADMIN_ONLY = "Only administrators can do this."
LOGGED_OUT = "You are logged out."

# Usage
FREE_CALLS_EXHAUSTED = (
    "You have used all {limit} free API calls. Your service will continue, "
    "but your free allowance has been exhausted."
)

# Follow sessions and drone
SESSION_NOT_FOUND = "Follow session not found."
SESSION_NOT_YOURS = "You can only control your own follow sessions."
SESSION_STILL_ACTIVE = "This follow session is still running. Stop it before deleting it."
SESSION_ENDED_SETTINGS = "This follow session has ended. You can rename it, but not change its distance or height."
SESSION_UPDATE_EMPTY = "Send at least one of name, distance_m or height_m to change."
SESSION_NAME_INVALID = "The name must be 1 to 80 characters."
DRONE_BUSY = "Another follow session already controls the drone."
DRONE_STOPPED = (
    "Emergency stop sent. On the ground the motors stop; in the air the drone hovers and lands where it is."
)
DRONE_STOP_FAILED = (
    "The emergency stop did NOT reach the drone ({reason}). Land it with the remote controller now."
)
DRONE_START_FAILED = "The drone could not take off: {reason}."
DRONE_LAND_FAILED = "The drone did not get the landing command ({reason}). Land it with the remote controller."

# Vision
IMAGE_REQUIRED = "Upload an image file (JPEG or PNG)."
IMAGE_TOO_LARGE = "The image is too large. The limit is {limit_mb} MB."
IMAGE_UNREADABLE = "That file could not be read as an image."
MODEL_UNAVAILABLE = "The person-detection model is not available on the server."

# Generic
SERVER_ERROR = "Something went wrong on the server. Try again."
