# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

# Sessions whose spans are in the KG (normalised) and whose symbolic state must be extracted.
NEW_SESSION_TO_SYMBOLIC_EXTRACTOR_Q = "new_session_to_symbolic_extractor"

# Sessions whose symbolic state is in the KG, for the failure detection worker.
NEW_SESSION_TO_FAILURE_DETECTION_Q = "new_session_to_failure_detection"
