import { TestBed } from "@angular/core/testing";
import { ResourceSummaryComponent } from "./resource-summary.component";

describe("ResourceSummaryComponent", () => {
  function setup(inputs: Record<string, unknown>) {
    const fixture = TestBed.createComponent(ResourceSummaryComponent);
    for (const [key, value] of Object.entries(inputs)) fixture.componentRef.setInput(key, value);
    return fixture;
  }

  for (const [memory, total] of [
    ["1.5Gi", "4.5 GiB"],
    ["0.5Gi", "1.5 GiB"],
    ["2.5G", "7.5 GB"],
    ["1Pi", "3 PiB"],
    ["1Ei", "3 EiB"],
    ["9223372036854775807", "27670116110564327421 B"],
  ]) {
    it("multiplies " + memory + " without losing precision", () => {
      // Arrange
      const fixture = setup({ copies: 3, memory });
      // Act
      fixture.detectChanges();
      // Assert
      expect(fixture.componentInstance.rows()[1].total).toBe(total);
    });
  }

  it("shows a single column of values for one copy", () => {
    // Arrange
    const fixture = setup({ copies: 1, cpu: "500m", memory: "1Gi", gpu: 0 });
    // Act
    fixture.detectChanges();
    // Assert
    expect(fixture.nativeElement.querySelectorAll("td").length).toBe(3);
    expect(fixture.nativeElement.textContent).not.toContain("Total for");
    expect(fixture.componentInstance.rows().map((row) => row.each)).toEqual(["0.5", "1 GiB", "0"]);
  });

  it("shows shared GPU units and exact decimal CPU totals", () => {
    // Arrange
    const fixture = setup({ copies: 3, cpu: "0.1", gpu: 0.5, gpuUnit: "GPU shares" });
    // Act
    fixture.detectChanges();
    // Assert
    const rows = fixture.componentInstance.rows();
    expect(rows[0].total).toBe("0.3");
    expect(rows[2]).toEqual({ label: "GPU shares", each: "0.5", total: "1.5" });
  });

  it("does not turn unknown values into zero", () => {
    // Arrange
    const fixture = setup({ copies: 2, cpu: "wrong", memory: "bad", gpu: null });
    // Act
    fixture.detectChanges();
    // Assert
    expect(
      fixture.componentInstance.rows().every((row) => row.each === "—" && row.total === "—"),
    ).toBeTrue();
  });

  for (const copies of [0, -1, 1.5, 101, NaN]) {
    it("hides invalid preview for " + copies, () => {
      // Arrange
      const fixture = setup({ copies });
      // Act
      fixture.detectChanges();
      // Assert
      expect(fixture.nativeElement.querySelector("table")).toBeNull();
    });
  }
});
