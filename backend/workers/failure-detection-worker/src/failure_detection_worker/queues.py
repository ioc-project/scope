# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

# Queue of the sessions whose symbolic state (claims, facts, tasks, ...) is in the KG and that
# the failure detectors must be run on. Fed by whatever writes the symbolic state.
NEW_SESSION_TO_FAILURE_DETECTION_Q = "new_session_to_failure_detection"
