import { describe, expect, it } from "vitest";
import {
  canResumeInspectionEditor,
  getCreateInspectionSubmitLabel,
  getInspectionActiveRevisionRequest,
  getInspectionAuditEntries,
  getInspectionItemSecondaryLine,
  getInspectionPreviousStage,
  getInspectionRegisterCoverage,
  getInspectionRegisterDetailRows,
  getInspectionRegisterRefs,
  getInspectionReturnActionLabel,
  getInspectionStageDisplayLabel,
  getInspectionStageEditorLabel,
  getInspectionValueTotals,
  getInspectionWorkflowContract,
  getInspectionWorkflowSteps,
  getSignedCertificates,
  hasSignedCertificate,
  requiresDepartmentalStockStage,
  type InspectionItemRecord,
} from "./inspectionUi";

type WorkflowStepsInput = Parameters<typeof getInspectionWorkflowSteps>[0];

/** Workflow input with no actors or timestamps recorded; tests override only what they assert on. */
function makeWorkflowInput(
  overrides: Partial<WorkflowStepsInput> &
    Pick<WorkflowStepsInput, "department_hierarchy_level" | "stage" | "rejection_stage">,
): WorkflowStepsInput {
  return {
    created_at: "2026-04-26T10:00:00Z",
    updated_at: "2026-04-26T10:00:00Z",
    initiated_at: null,
    initiated_by_name: null,
    initiated_by: null,
    stock_filled_by: null,
    stock_filled_by_name: null,
    stock_filled_at: null,
    central_store_filled_by: null,
    central_store_filled_by_name: null,
    central_store_filled_at: null,
    finance_reviewed_by: null,
    finance_reviewed_by_name: null,
    finance_reviewed_at: null,
    ...overrides,
  };
}

/** A blank inspection line item; tests override only the fields under test. */
function makeItem(overrides: Partial<InspectionItemRecord>): InspectionItemRecord {
  return {
    item: null,
    item_description: "",
    item_specifications: "",
    tendered_quantity: 0,
    accepted_quantity: 0,
    rejected_quantity: 0,
    unit_price: 0,
    remarks: "",
    stock_register: null,
    stock_register_no: "",
    stock_register_page_no: "",
    stock_entry_date: "",
    central_register: null,
    central_register_no: "",
    central_register_page_no: "",
    batch_number: "",
    manufactured_date: "",
    expiry_date: "",
    ...overrides,
  };
}

describe("inspection UI helpers", () => {
  it("treats non-root departments as requiring stock details", () => {
    expect(requiresDepartmentalStockStage({ department_hierarchy_level: 2 })).toBe(true);
    expect(requiresDepartmentalStockStage({ department_hierarchy_level: 1 })).toBe(true);
  });

  it("skips stock details for root-level departments", () => {
    expect(requiresDepartmentalStockStage({ department_hierarchy_level: 0 })).toBe(false);
  });

  it("labels root-level create submission as central register", () => {
    expect(getCreateInspectionSubmitLabel(0)).toBe("Submit to Central Store");
    expect(getCreateInspectionSubmitLabel(2)).toBe("Submit to Stock Details");
    expect(getCreateInspectionSubmitLabel(null)).toBe("Submit to Stock Details");
  });

  it("builds the departmental workflow in order and marks the current step", () => {
    expect(
      getInspectionWorkflowSteps(makeWorkflowInput({
        department_hierarchy_level: 2,
        stage: "STOCK_DETAILS",
        rejection_stage: null,
      })).map(step => [step.key, step.state]),
    ).toEqual([
      ["DRAFT", "complete"],
      ["STOCK_DETAILS", "current"],
      ["CENTRAL_REGISTER", "upcoming"],
      ["FINANCE_REVIEW", "upcoming"],
      ["SIGNED_CERTIFICATE", "upcoming"],
      ["COMPLETED", "upcoming"],
    ]);
  });

  it("builds the main-university workflow without the stock-details stage", () => {
    expect(
      getInspectionWorkflowSteps(makeWorkflowInput({
        department_hierarchy_level: 0,
        stage: "CENTRAL_REGISTER",
        rejection_stage: null,
      })).map(step => [step.key, step.state]),
    ).toEqual([
      ["DRAFT", "complete"],
      ["CENTRAL_REGISTER", "current"],
      ["FINANCE_REVIEW", "upcoming"],
      ["SIGNED_CERTIFICATE", "upcoming"],
      ["COMPLETED", "upcoming"],
    ]);
  });

  it("marks the rejection source step instead of pretending later stages completed", () => {
    expect(
      getInspectionWorkflowSteps(makeWorkflowInput({
        department_hierarchy_level: 2,
        stage: "REJECTED",
        rejection_stage: "FINANCE_REVIEW",
      })).map(step => [step.key, step.state]),
    ).toEqual([
      ["DRAFT", "complete"],
      ["STOCK_DETAILS", "complete"],
      ["CENTRAL_REGISTER", "complete"],
      ["FINANCE_REVIEW", "rejected"],
      ["SIGNED_CERTIFICATE", "upcoming"],
      ["COMPLETED", "upcoming"],
    ]);
  });

  it("adds workflow ownership details for completed, current, and upcoming stages", () => {
    expect(
      getInspectionWorkflowSteps({
        department_hierarchy_level: 2,
        stage: "CENTRAL_REGISTER",
        rejection_stage: null,
        created_at: "2026-04-26T10:00:00Z",
        updated_at: "2026-04-26T15:20:00Z",
        initiated_at: "2026-04-26T10:05:00Z",
        initiated_by_name: "Ayesha Khan",
        initiated_by: 1,
        stock_filled_by_name: "Saad Ahmed",
        stock_filled_by: 9,
        stock_filled_at: "2026-04-26T12:00:00Z",
        central_store_filled_by_name: null,
        central_store_filled_by: null,
        central_store_filled_at: null,
        finance_reviewed_by_name: null,
        finance_reviewed_by: null,
        finance_reviewed_at: null,
      } as any),
    ).toMatchObject([
      {
        key: "DRAFT",
        state: "complete",
        ownerLabel: "Ayesha Khan",
        activityAt: "2026-04-26T10:05:00Z",
      },
      {
        key: "STOCK_DETAILS",
        state: "complete",
        ownerLabel: "Saad Ahmed",
        activityAt: "2026-04-26T12:00:00Z",
      },
      {
        key: "CENTRAL_REGISTER",
        state: "current",
        ownerLabel: "Central register pending",
        activityAt: "2026-04-26T15:20:00Z",
      },
      {
        key: "FINANCE_REVIEW",
        state: "upcoming",
        ownerLabel: "Finance review pending",
        activityAt: null,
      },
      {
        key: "SIGNED_CERTIFICATE",
        state: "upcoming",
        ownerLabel: "Signed certificate pending",
        activityAt: null,
      },
      {
        key: "COMPLETED",
        state: "upcoming",
        ownerLabel: "Pending finalization",
        activityAt: "2026-04-26T15:20:00Z",
      },
    ]);
  });

  it("keeps the completion timestamp visible on the completed card", () => {
    expect(
      getInspectionWorkflowSteps({
        department_hierarchy_level: 2,
        stage: "COMPLETED",
        rejection_stage: null,
        created_at: "2026-04-26T10:00:00Z",
        updated_at: "2026-04-26T22:20:00Z",
        initiated_at: "2026-04-26T10:05:00Z",
        initiated_by_name: "Ayesha Khan",
        initiated_by: 1,
        stock_filled_by_name: "Saad Ahmed",
        stock_filled_by: 9,
        stock_filled_at: "2026-04-26T12:00:00Z",
        central_store_filled_by_name: "Ali Raza",
        central_store_filled_by: 12,
        central_store_filled_at: "2026-04-26T18:00:00Z",
        finance_reviewed_by_name: "Nida Qureshi",
        finance_reviewed_by: 13,
        finance_reviewed_at: "2026-04-26T22:20:00Z",
        completed_by_name: "Bilal Ahmed",
        completed_by: 21,
        completed_at: "2026-04-27T09:00:00Z",
      } as any).at(-1),
    ).toMatchObject({
      key: "COMPLETED",
      state: "current",
      ownerLabel: "Bilal Ahmed",
      activityAt: "2026-04-27T09:00:00Z",
    });
  });

  it("returns finance review as a resumable stage label", () => {
    expect(getInspectionStageEditorLabel("FINANCE_REVIEW")).toBe("Review finance");
  });

  it("maps workflow returns to the correct previous stage for departmental and root inspections", () => {
    expect(getInspectionPreviousStage({ stage: "SIGNED_CERTIFICATE", department_hierarchy_level: 2 })).toBe("FINANCE_REVIEW");
    expect(getInspectionPreviousStage({ stage: "FINANCE_REVIEW", department_hierarchy_level: 2 })).toBe("CENTRAL_REGISTER");
    expect(getInspectionPreviousStage({ stage: "CENTRAL_REGISTER", department_hierarchy_level: 2 })).toBe("STOCK_DETAILS");
    expect(getInspectionPreviousStage({ stage: "CENTRAL_REGISTER", department_hierarchy_level: 0 })).toBe("DRAFT");
    expect(getInspectionPreviousStage({ stage: "STOCK_DETAILS", department_hierarchy_level: 2 })).toBe("DRAFT");
    expect(getInspectionPreviousStage({ stage: "DRAFT", department_hierarchy_level: 2 })).toBeNull();
  });

  it("builds return button labels from the previous workflow step", () => {
    expect(getInspectionReturnActionLabel({ stage: "SIGNED_CERTIFICATE", department_hierarchy_level: 2 })).toBe("Return to Finance Review");
    expect(getInspectionReturnActionLabel({ stage: "FINANCE_REVIEW", department_hierarchy_level: 2 })).toBe("Return to Central Store");
    expect(getInspectionReturnActionLabel({ stage: "CENTRAL_REGISTER", department_hierarchy_level: 0 })).toBe("Return to Draft");
  });

  it("exposes active revision requests only while the certificate sits on the returned stage", () => {
    expect(
      getInspectionActiveRevisionRequest({
        stage: "STOCK_DETAILS",
        department_hierarchy_level: 2,
        revision_requested_reason: "Please fix the department page reference.",
        revision_requested_at: "2026-04-27T09:15:00Z",
        revision_requested_by_name: "Ali Raza",
        revision_requested_by: 17,
        revision_requested_from_stage: "CENTRAL_REGISTER",
      } as any),
    ).toEqual({
      actor: "Ali Raza",
      reason: "Please fix the department page reference.",
      requestedAt: "2026-04-27T09:15:00Z",
      fromStage: "CENTRAL_REGISTER",
      toStage: "STOCK_DETAILS",
    });

    expect(
      getInspectionActiveRevisionRequest({
        stage: "CENTRAL_REGISTER",
        department_hierarchy_level: 2,
        revision_requested_reason: "Please fix the department page reference.",
        revision_requested_at: "2026-04-27T09:15:00Z",
        revision_requested_by_name: "Ali Raza",
        revision_requested_by: 17,
        revision_requested_from_stage: "CENTRAL_REGISTER",
      } as any),
    ).toBeNull();
  });

  it("hides revision banners when no return reason is recorded", () => {
    expect(
      getInspectionActiveRevisionRequest({
        stage: "DRAFT",
        department_hierarchy_level: 0,
        revision_requested_reason: null,
        revision_requested_at: null,
        revision_requested_by_name: null,
        revision_requested_by: null,
        revision_requested_from_stage: null,
      } as any),
    ).toBeNull();
  });

  it("shows cancelled when a closed inspection was cancelled by finance", () => {
    expect(getInspectionStageDisplayLabel({ stage: "REJECTED", status: "CANCELLED" })).toBe("Cancelled");
    expect(getInspectionStageDisplayLabel({ stage: "REJECTED", status: "REJECTED" })).toBe("Rejected");
  });

  it("falls back for legacy or unknown inspection stage values from the API", () => {
    expect(getInspectionStageDisplayLabel({ stage: "PENDING", status: "PENDING" } as any)).toBe("Pending");
    expect(getInspectionStageDisplayLabel({ stage: "FINANCE", status: "IN_PROGRESS" } as any)).toBe("Finance");
    expect(getInspectionStageDisplayLabel({ stage: null, status: "PENDING" } as any)).toBe("Unknown Stage");
  });

  it("allows finance review to reopen through the shared resume helper", () => {
    expect(
      canResumeInspectionEditor(
        {
          stage: "FINANCE_REVIEW",
        },
        true,
        stage => stage === "review_finance",
      ),
    ).toBe(true);
  });

  it("allows a stage-one initiator to reopen a draft without broad manage capability", () => {
    expect(
      canResumeInspectionEditor(
        {
          stage: "DRAFT",
        },
        false,
        stage => stage === "initiate_inspection",
      ),
    ).toBe(true);
  });

  it("builds a workflow contract that blocks advancement without the required stage permission", () => {
    expect(
      getInspectionWorkflowContract(
        {
          id: 42,
          stage: "STOCK_DETAILS",
          status: "ACTIVE",
          department_hierarchy_level: 2,
        },
        {
          canManage: true,
          hasStage: () => false,
          busyAction: null,
        },
      ),
    ).toMatchObject({
      recordId: 42,
      currentStage: "STOCK_DETAILS",
      nextStage: "CENTRAL_REGISTER",
      transition: "submit_to_central_register",
      requiredInspectionStage: "fill_stock_details",
      canAdvance: false,
      blockedReason:
        "You need inspection stage permission fill_stock_details to advance Stock Details.",
    });
  });

  it("builds a workflow contract that allows root-level draft advancement to central register", () => {
    expect(
      getInspectionWorkflowContract(
        {
          id: 43,
          stage: "DRAFT",
          status: "DRAFT",
          department_hierarchy_level: 0,
        },
        {
          canManage: true,
          hasStage: stage => stage === "initiate_inspection",
          busyAction: null,
        },
      ),
    ).toMatchObject({
      recordId: 43,
      currentStage: "DRAFT",
      nextStage: "CENTRAL_REGISTER",
      transition: "initiate",
      requiredInspectionStage: "initiate_inspection",
      canAdvance: true,
      blockedReason: null,
    });
  });

  it("collects compact register references without duplicating repeated rows", () => {
    expect(
      getInspectionRegisterRefs([
        {
          stock_register_name: "ITS-2026",
          stock_register_no: "RAW-001",
          stock_register_page_no: "22",
          central_register_name: "CENT-2026",
          central_register_no: "C-001",
          central_register_page_no: "11",
        },
        {
          stock_register_name: "ITS-2026",
          stock_register_no: "RAW-001",
          stock_register_page_no: "22",
          central_register_name: "CENT-2026",
          central_register_no: "C-001",
          central_register_page_no: "11",
        },
        {
          stock_register_name: "",
          stock_register_no: "DPT-RAW-7",
          stock_register_page_no: "",
          central_register_name: "",
          central_register_no: "CENT-RAW-9",
          central_register_page_no: "4",
        },
      ], "stock"),
    ).toEqual([
      "ITS-2026 / p.22",
      "DPT-RAW-7",
    ]);

    expect(
      getInspectionRegisterRefs([
        {
          stock_register_name: "ITS-2026",
          stock_register_no: "RAW-001",
          stock_register_page_no: "22",
          central_register_name: "CENT-2026",
          central_register_no: "C-001",
          central_register_page_no: "11",
        },
        {
          stock_register_name: "",
          stock_register_no: "DPT-RAW-7",
          stock_register_page_no: "",
          central_register_name: "",
          central_register_no: "CENT-RAW-9",
          central_register_page_no: "4",
        },
      ], "central"),
    ).toEqual([
      "CENT-2026 / p.11",
      "CENT-RAW-9 / p.4",
    ]);
  });

  it("omits empty inspection secondary text instead of showing placeholder copy", () => {
    expect(getInspectionItemSecondaryLine({ item_specifications: "  Dell i7  ", item_code: "ITEM-01" })).toBe("Dell i7");
    expect(getInspectionItemSecondaryLine({ item_specifications: "", item_code: "ITEM-01" })).toBe("ITEM-01");
    expect(getInspectionItemSecondaryLine({ item_specifications: " ", item_code: "   " })).toBeNull();
  });

  it("builds register detail rows with departmental dates and central references", () => {
    expect(
      getInspectionRegisterDetailRows({
        items: [
          makeItem({
            item_description: "Dell Latitude",
            item_name: "Dell Latitude",
            accepted_quantity: 2,
            stock_register_name: "DPT-RAW-1",
            stock_register_no: "",
            stock_register_page_no: "12",
            stock_entry_date: "2026-05-03",
            central_register_name: "CENT-RAW-1",
            central_register_no: "",
            central_register_page_no: "8",
          }),
          makeItem({
            item_description: "Desk Chair",
            item_name: "Desk Chair",
            accepted_quantity: 0,
            stock_register_name: "DPT-RAW-2",
            stock_register_no: "",
            stock_register_page_no: "4",
            stock_entry_date: "2026-05-03",
            central_register_name: "CENT-RAW-2",
            central_register_no: "",
            central_register_page_no: "9",
          }),
          makeItem({
            item_description: "Optical Mouse",
            item_name: "Optical Mouse",
            accepted_quantity: 1,
            stock_register_name: "",
            stock_register_no: "DPT-RAW-3",
            stock_register_page_no: "",
            stock_entry_date: "",
            central_register_name: "",
            central_register_no: "CENT-RAW-3",
            central_register_page_no: "11",
          }),
        ],
      }),
    ).toEqual([
      {
        itemLabel: "Dell Latitude",
        acceptedQuantity: 2,
        stockRegisterRef: "DPT-RAW-1 / p.12",
        stockEntryDate: "2026-05-03",
        centralRegisterRef: "CENT-RAW-1 / p.8",
      },
      {
        itemLabel: "Optical Mouse",
        acceptedQuantity: 1,
        stockRegisterRef: "DPT-RAW-3",
        stockEntryDate: null,
        centralRegisterRef: "CENT-RAW-3 / p.11",
      },
    ]);
  });

  it("computes tendered accepted and rejected value totals from mixed price types", () => {
    expect(
      getInspectionValueTotals({
        items: [
          makeItem({
            tendered_quantity: 5,
            accepted_quantity: 4,
            rejected_quantity: 1,
            unit_price: "123.50",
          }),
          makeItem({
            tendered_quantity: 2,
            accepted_quantity: 2,
            rejected_quantity: 0,
            unit_price: 10.25,
          }),
          makeItem({
            tendered_quantity: 1,
            accepted_quantity: 0,
            rejected_quantity: 1,
            unit_price: "invalid",
          }),
        ],
      }),
    ).toEqual({
      tendered: 638,
      accepted: 514.5,
      rejected: 123.5,
    });
  });

  it("calculates register coverage for the review metrics card", () => {
    expect(
      getInspectionRegisterCoverage({
        department_hierarchy_level: 2,
        items: [
          makeItem({
            stock_register_name: "ITS-2026",
            stock_register_no: "RAW-001",
            stock_register_page_no: "22",
            central_register_name: "CENT-2026",
            central_register_no: "C-001",
            central_register_page_no: "11",
          }),
          makeItem({
            stock_register_name: "",
            stock_register_no: "",
            stock_register_page_no: "",
            central_register_name: "CENT-2026",
            central_register_no: "C-001",
            central_register_page_no: "14",
          }),
          makeItem({
            stock_register_name: "ITS-2026",
            stock_register_no: "RAW-001",
            stock_register_page_no: "40",
            central_register_name: "",
            central_register_no: "",
            central_register_page_no: "",
          }),
        ],
      }),
    ).toEqual({
      totalItems: 3,
      fullyCoveredItems: 1,
      stockCoveredItems: 2,
      centralCoveredItems: 2,
      requiresStockStage: true,
    });
  });

  it("collapses created and initiated into a single audit stage entry", () => {
    const entries = getInspectionAuditEntries({
      stage: "CENTRAL_REGISTER",
      status: "IN_PROGRESS",
      department_hierarchy_level: 2,
      created_at: "2026-04-26T10:28:00Z",
      initiated_at: "2026-04-26T10:28:00Z",
      initiated_by_name: "admin",
      initiated_by: 1,
      stock_filled_by: 9,
      stock_filled_by_name: "admin",
      stock_filled_at: "2026-04-26T12:00:00Z",
      central_store_filled_by: null,
      central_store_filled_by_name: null,
      central_store_filled_at: null,
      finance_reviewed_by: null,
      finance_reviewed_by_name: null,
      finance_reviewed_at: null,
      finance_check_date: null,
      rejected_by: null,
      rejected_by_name: null,
      rejected_at: null,
      rejection_reason: null,
      updated_at: "2026-04-26T12:30:00Z",
    });

    expect(entries.filter(entry => entry.label.includes("Created") || entry.label.includes("Initiated"))).toEqual([
      {
        key: "created",
        label: "Created / Initiated",
        actor: "admin",
        when: "2026-04-26T10:28:00Z",
        note: "Certificate record created and moved into the inspection workflow",
        tone: "default",
      },
    ]);
  });

  it("uses stage usernames in audit entries instead of numeric ids when available", () => {
    const entries = getInspectionAuditEntries({
      stage: "REJECTED",
      status: "REJECTED",
      department_hierarchy_level: 2,
      created_at: "2026-04-26T10:28:00Z",
      initiated_at: "2026-04-26T10:28:00Z",
      initiated_by_name: "admin",
      initiated_by: 1,
      stock_filled_by: 9,
      stock_filled_by_name: "admin",
      stock_filled_at: "2026-04-26T12:00:00Z",
      central_store_filled_by: 9,
      central_store_filled_by_name: "admin",
      central_store_filled_at: "2026-04-26T12:20:00Z",
      finance_reviewed_by: 9,
      finance_reviewed_by_name: "admin",
      finance_reviewed_at: "2026-04-26T12:40:00Z",
      finance_check_date: null,
      rejected_by: 9,
      rejected_by_name: "admin",
      rejected_at: "2026-04-26T13:00:00Z",
      rejection_reason: "Incorrect document",
      updated_at: "2026-04-26T13:00:00Z",
    });

    expect(entries.find(entry => entry.key === "stock_details")?.actor).toBe("admin");
    expect(entries.find(entry => entry.key === "central_register")?.actor).toBe("admin");
    expect(entries.find(entry => entry.key === "finance_review")?.actor).toBe("admin");
    expect(entries.find(entry => entry.key === "rejected")?.actor).toBe("admin");
  });

});

describe("signed inspection certificate", () => {
  const supporting = { id: 1, file: "/m/invoice.pdf", label: "invoice.pdf", doc_type: "SUPPORTING" as const, uploaded_at: "2026-11-01T10:00:00Z" };
  const signedOld = { id: 2, file: "/m/signed-a.pdf", label: "signed-a.pdf", doc_type: "SIGNED_CERTIFICATE" as const, uploaded_at: "2026-11-02T10:00:00Z" };
  const signedNew = { id: 3, file: "/m/signed-b.pdf", label: "signed-b.pdf", doc_type: "SIGNED_CERTIFICATE" as const, uploaded_at: "2026-11-03T10:00:00Z" };

  it("does not count a supporting document as the signed certificate", () => {
    expect(hasSignedCertificate({ documents: [supporting] })).toBe(false);
    expect(hasSignedCertificate({ documents: [] })).toBe(false);
    // list payloads carry no documents at all
    expect(hasSignedCertificate({})).toBe(false);
  });

  it("returns signed certificates newest first", () => {
    expect(
      getSignedCertificates({ documents: [signedOld, supporting, signedNew] }).map(d => d.id),
    ).toEqual([3, 2]);
  });

  const atStageFive = (documents: unknown[]) => ({
    department_hierarchy_level: 2,
    stage: "SIGNED_CERTIFICATE",
    rejection_stage: null,
    created_at: "2026-11-01T10:00:00Z",
    updated_at: "2026-11-03T10:00:00Z",
    initiated_at: "2026-11-01T10:05:00Z",
    initiated_by_name: "Ayesha Khan",
    initiated_by: 1,
    stock_filled_by_name: "Saad Ahmed",
    stock_filled_by: 9,
    stock_filled_at: "2026-11-01T12:00:00Z",
    central_store_filled_by_name: "Mr Asad",
    central_store_filled_by: 4,
    central_store_filled_at: "2026-11-02T09:00:00Z",
    finance_reviewed_by_name: "Mr Ali",
    finance_reviewed_by: 5,
    finance_reviewed_at: "2026-11-02T15:00:00Z",
    documents,
  }) as any;

  it("puts the signed certificate after finance review as its own step", () => {
    const steps = getInspectionWorkflowSteps(atStageFive([]));
    expect(steps.map(step => [step.key, step.state])).toEqual([
      ["DRAFT", "complete"],
      ["STOCK_DETAILS", "complete"],
      ["CENTRAL_REGISTER", "complete"],
      ["FINANCE_REVIEW", "complete"],
      ["SIGNED_CERTIFICATE", "current"],
      ["COMPLETED", "upcoming"],
    ]);
  });

  it("tells the user stage 5 is waiting on the signed certificate", () => {
    const stage = getInspectionWorkflowSteps(atStageFive([supporting])).find(step => step.key === "SIGNED_CERTIFICATE");
    expect(stage?.ownerLabel).toBe("Awaiting signed certificate");
  });

  it("credits the uploader once the certificate is on file", () => {
    const stage = getInspectionWorkflowSteps(
      atStageFive([{ ...signedNew, uploaded_by_name: "Mr Ali" }]),
    ).find(step => step.key === "SIGNED_CERTIFICATE");
    expect(stage?.ownerLabel).toBe("Mr Ali");
    expect(stage?.activityAt).toBe(signedNew.uploaded_at);
  });

  it("ignores a copy signed before finance re-approved the certificate", () => {
    const reapproved = { finance_reviewed_at: "2026-11-02T12:00:00Z" };
    expect(hasSignedCertificate({ ...reapproved, documents: [signedOld] })).toBe(false);
    expect(hasSignedCertificate({ ...reapproved, documents: [signedOld, signedNew] })).toBe(true);
    // superseded copies are still listed for the record
    expect(getSignedCertificates({ ...reapproved, documents: [signedOld, signedNew] })).toHaveLength(2);
  });

  it("does not show a finished pre-stage-5 inspection as waiting for a signature", () => {
    const legacy = {
      ...atStageFive([supporting]),
      stage: "COMPLETED",
      status: "COMPLETED",
      completed_by_name: "Mr Ali",
      completed_by: 5,
      completed_at: "2026-11-02T15:00:00Z",
    };
    const stage = getInspectionWorkflowSteps(legacy).find(step => step.key === "SIGNED_CERTIFICATE");
    expect(stage?.state).toBe("complete");
    expect(stage?.ownerLabel).toBe("Mr Ali");

    const entry = getInspectionAuditEntries(legacy).find(e => e.key === "signed_certificate");
    expect(entry?.note).toBe("Completed before the signed-certificate step");
    expect(entry?.tone).toBe("default");
  });
});
