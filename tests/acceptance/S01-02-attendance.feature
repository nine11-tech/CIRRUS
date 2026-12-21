Feature: S01-02 reviewed attendance against a versioned synthetic official roster
  R3 V1 proposal; R1 and R4 approval pending.
  This is a readable specification mapped to stdlib unittest, not a Gherkin runner.
  Background:
    Given synthetic session "synthetic-session" uses roster "synthetic-roster" version 1
    And the official student order is SYN-003, SYN-001, SYN-006, SYN-002, SYN-005, SYN-004

  # test_known_face_proposes_p_but_missing_students_have_no_a
  Scenario: Known faces propose presence while missing faces remain undecided
    Given a reliable recognition of SYN-001 and no detection of SYN-003 or SYN-006
    When the result is reconciled with the official roster
    Then SYN-001 may be proposed P and the session still requires review
    And SYN-003 and SYN-006 have no final status and no automatic A

  # test_unknown_ambiguous_and_both_duplicate_detections_are_flagged
  Scenario: Unknown, duplicate and ambiguous faces require human resolution
    Given an unknown face, two detections of SYN-001 and a face matching SYN-004 or SYN-005
    When the result is reconciled
    Then every uncertain or duplicate detection is flagged for review
    And each official student still has only one draft row

  # test_unreviewed_finalization_and_export_are_rejected
  Scenario: Recognition alone cannot finalize or export attendance
    Given a completed recognition result without human review
    When finalization or final CSV export is requested
    Then the request is rejected without final attendance or audit mutations

  # test_reviewed_export_matches_golden_csv_in_roster_order
  Scenario: Reviewed export matches the expected P/A rows
    Given the recorded synthetic identity resolutions and individual P/A decisions
    When an authorized reviewer finalizes the session and exports CSV
    Then the CSV equals expected-reviewed.csv exactly
    And every official student appears exactly once in the original roster order

  # test_csv_comparison_rejects_wrong_status_order_missing_and_duplicate_rows
  Scenario: The acceptance comparison rejects an incorrect export
    Given a reviewed final export and an expected CSV
    When a status, student order, missing row or duplicate row differs
    Then the acceptance comparison fails

  # test_each_absence_requires_its_own_explicit_decision
  Scenario: Each absence needs an explicit human confirmation
    Given a review without the individual decision for SYN-004 or SYN-006
    When finalization is requested
    Then no missing decision is inferred as A and finalization is rejected

  # test_duplicate_extra_and_invalid_attendance_decisions_are_rejected
  Scenario: Every roster student needs one valid reasoned P/A decision
    Given duplicated or extra identities, an invalid status or a blank decision reason
    When finalization is requested
    Then the review is rejected without partially finalizing attendance

  # test_unresolved_flags_block_finalization
  # test_invalid_identity_resolutions_are_rejected
  Scenario: Identity resolutions must be complete and valid
    Given an unresolved flagged detection or an invalid or duplicate resolution
    When finalization is requested
    Then the review is rejected without final attendance

  # test_failed_incomplete_and_absent_results_cannot_finalize
  Scenario: Failed, incomplete or absent recognition never finalizes automatically
    Given a failed, incomplete or absent recognition result
    When finalization is requested
    Then this V1 adapter rejects finalization and final CSV export

  # test_no_face_result_needs_explicit_manual_verification
  Scenario: Zero faces does not mean all students are absent
    Given a completed result containing no faces
    When no explicit manual verification of the session has been recorded
    Then finalization and final CSV export are rejected
    But an authorized explicit manual verification with individual decisions may finalize

  # test_low_confidence_and_outside_roster_need_resolution
  Scenario: Low-confidence and outside-roster identities are reviewed
    Given a low-confidence detection or an identity outside the official roster
    When reconciliation and finalization are attempted
    Then the detection is flagged and cannot silently add or identify a student
    And an explicit reasoned exclusion can resolve it without adding a roster row

  # test_unauthorized_review_cannot_change_attendance
  Scenario: An unauthorized user cannot modify attendance through review or finalization
    Given a user without permission for the module
    When the user submits decisions and requests finalization
    Then the operation is rejected without attendance or audit changes

  # test_review_requires_who_when_what_and_why
  # test_corrections_and_absences_have_audit_before_after_and_reason
  # test_human_can_override_proposed_presence_with_audited_absence
  Scenario: Manual corrections and absences are auditable
    Given SYN-003 is manually confirmed P despite no detected face
    And SYN-004 and SYN-006 have individually confirmed absences
    When an authorized reviewer finalizes the recorded decisions
    Then each decision and identity resolution records who, when, what, before, after and why
    And missing reviewer, time or reason causes rejection
    And a false proposed P may be corrected to A only by explicit reasoned human confirmation

  # test_replayed_event_has_no_duplicate_business_effect
  # test_conflicting_event_id_is_rejected_without_change
  Scenario: Replaying recognition has no duplicate business effect
    Given a result already received before or after finalization
    When the identical event is replayed
    Then no attendance or audit row is duplicated
    And reusing its ID with different content is rejected

  # test_session_snapshot_and_result_must_match_review
  # test_wrong_session_or_roster_result_is_rejected
  # test_snapshot_is_copied_and_roster_duplicates_rejected
  # test_new_result_invalidates_old_review
  Scenario: Review is bound to a precise session, roster snapshot and recognition result
    Given a versioned roster copied for the session and a review of a precise result
    When a different session, snapshot, version or newer result is supplied
    Then a mismatched result or stale review is rejected
    And changing the source roster cannot silently change the session snapshot
    And duplicate students in the snapshot are rejected

  # test_finalized_session_rejects_review_changes_and_late_results
  Scenario: Final attendance cannot be silently changed
    Given an authorized reviewed and finalized session
    When an ordinary decision change or a new late result is submitted
    Then the final CSV and audit remain unchanged
    And a separate explicitly authorized and traceable correction workflow is required

  # R1 review additions; the 16 scenarios above retain their original meaning.
  # test_reviewed_export_matches_golden_csv_in_roster_order
  Scenario: Authenticated authorized exporter receives the exact reviewed CSV
    Given the trusted session snapshot belongs to synthetic-module
    And the synthetic authority authenticated the reviewer with export permission for that module
    When the session is reviewed and finalized and that actor requests export
    Then the CSV equals expected-reviewed.csv exactly in the official roster order

  # test_export_denies_same_actor_for_another_module
  Scenario: The same actor cannot export a different module without permission
    Given the actor can export synthetic-module but not synthetic-other-module
    And a different finalized session belongs to the trusted synthetic-other-module snapshot
    When that actor requests its CSV even after changing the caller's source roster module
    Then export is denied using the module captured from the trusted session snapshot
    But an actor with export permission for synthetic-other-module can export that session

  # test_export_denies_unauthenticated_actor
  # test_export_rechecks_authentication_on_every_read
  Scenario: Every export requires a current authenticated context
    Given a reviewed and finalized session
    When export is requested without authentication or with a revoked synthetic context
    Then no CSV is returned and attendance and audit remain unchanged

  # test_export_denies_insufficient_permission
  Scenario: Review permission alone does not authorize export
    Given an authenticated actor has attendance.review but no attendance.export for the module
    And the session has been reviewed and finalized
    When that actor requests the CSV
    Then module-scoped authorization denies export without exposing attendance rows

  # test_authorized_actor_cannot_export_unfinalized_session
  Scenario: Authorized export still requires human-reviewed finalization
    Given an authenticated actor has export permission for the trusted module
    And the recognition result has not been reviewed and finalized
    When that actor requests export
    Then export is denied without CSV or attendance mutations

  # test_export_rejects_spoofed_identity_role_and_module
  # test_export_without_authorization_adapter_is_denied
  # test_snapshot_requires_a_trusted_module_binding
  Scenario: Caller assertions cannot replace trusted export authorization
    Given access checks use the injected synthetic authority and the session snapshot module
    When a caller supplies a forged identity or admin role or tries to supply the target module
    Then those assertions cannot authorize export
    And a missing authorization adapter or missing trusted module cannot grant access

  # test_duplicate_detection_ids_are_rejected_without_deduplication
  Scenario: Repeated detection identifiers invalidate the recognition result
    Given two detections in one result use the same detection_id with identical or different content
    When the result is received
    Then it is rejected without overwriting or silently deduplicating a detection
    And no review of the rejected result can finalize or export attendance

  # test_invalid_recognition_outcomes_are_rejected
  Scenario: Required recognition outcome must be in the existing domain
    Given a result has an unsupported or missing outcome or an outcome of the wrong type
    When the result is received
    Then it is rejected without storing the result or finalizing P/A decisions
    And completed, incomplete and failed retain their existing distinct meanings

  # test_invalid_assessment_values_are_rejected
  Scenario: Required assessment must be in the existing domain
    Given a detection has an unsupported or missing assessment or an assessment of the wrong type
    When the result is received
    Then it is rejected rather than converted to unknown or to an attendance decision
    And reliable, unknown, ambiguous and low_confidence remain the only permitted values

  # test_invalid_detection_identifiers_are_rejected
  # test_malformed_detection_collections_and_candidates_are_rejected
  Scenario: Malformed detection structure is never an empty valid result
    Given detections or candidates have an invalid structure or a detection identifier is missing or malformed
    When the result is received
    Then it is rejected without partial result, event receipt, attendance or audit mutations
    And it cannot be interpreted as zero faces or used to finalize or export attendance

  # test_malformed_result_cannot_replace_current_recognition
  Scenario: Malformed input cannot replace the current valid result
    Given a valid recognition result is already accepted
    When a new result has duplicate detection IDs or an invalid outcome or assessment
    Then the original result and its event receipt remain unchanged
    And a review referring to the rejected result cannot finalize or export attendance
    But the original valid result can still be finalized with its own authorized review
