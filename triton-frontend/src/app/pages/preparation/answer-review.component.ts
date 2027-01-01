import { DatePipe } from "@angular/common";
import {
  Component,
  computed,
  input,
  linkedSignal,
  output,
  Pipe,
  PipeTransform,
  untracked,
} from "@angular/core";
import { MatButtonModule } from "@angular/material/button";
import type {
  AnswerDecision,
  ReviewExample,
  ValidationAttempt,
  ValidationChoice,
} from "./preparation-api.service";

function validExample(example: ReviewExample) {
  return [example?.input, example?.answer].every(
    (value) =>
      !!value &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      Object.keys(value).length > 0,
  );
}

export function reviewFor(choice: ValidationChoice | undefined, attempts: ValidationAttempt[]) {
  if (!choice?.reviewAttempt) return null;
  const run = attempts.find((item) => item.id === choice.reviewAttempt);
  const examples = run?.result.reviewExamples;
  const digest = run?.result.report?.engineerReview?.responseDigest;
  if (
    !run ||
    run.state !== "succeeded" ||
    run.result.manifestDigest !== choice.identity ||
    (run.result.report?.status ?? run.result.outcome) !== "awaiting_review" ||
    !digest ||
    !Array.isArray(examples) ||
    !examples.length ||
    !examples.every(validExample)
  )
    return null;

  const previous = attempts
    .filter(
      (item) =>
        item.result.manifestDigest === choice.identity &&
        Date.parse(item.created_at ?? "") < Date.parse(run.created_at ?? "") &&
        item.result.reviewExamples?.length,
    )
    .sort((a, b) => Date.parse(b.created_at!) - Date.parse(a.created_at!))
    .at(0);
  return {
    identity: choice.identity,
    run: run.id,
    createdAt: run.created_at,
    digest,
    examples,
    previous,
    canReview: !!choice.canReview,
  };
}

@Pipe({ name: "reviewText" })
export class ReviewTextPipe implements PipeTransform {
  transform(fields: Record<string, unknown>) {
    const values = Object.values(fields);
    if (values.length === 1) {
      const field = values[0];
      const value = Array.isArray(field) && field.length === 1 ? field[0] : field;
      if (typeof value === "string") return value.trim() ? value : "(Empty text)";
    }
    return JSON.stringify(fields, null, 2);
  }
}

interface Draft {
  passed: boolean | null;
  comment: string;
}

@Component({
  selector: "app-answer-review",
  imports: [DatePipe, MatButtonModule, ReviewTextPipe],
  templateUrl: "./answer-review.component.html",
  styleUrl: "./answer-review.component.scss",
})
export class AnswerReviewComponent {
  readonly review = input.required<NonNullable<ReturnType<typeof reviewFor>>>();
  readonly expected = input<string | null>();
  readonly saving = input(false);
  readonly disabled = input(false);
  readonly submitReview = output<AnswerDecision[]>();

  // Refreshes replace the API objects. Keep drafts only for the same captured answers and access.
  private readonly key = computed(() => {
    const { identity, run, digest, canReview } = this.review();
    return [identity, run, digest, canReview].join("/");
  });
  readonly index = linkedSignal({ source: this.key, computation: () => 0 });
  readonly drafts = linkedSignal({
    source: this.key,
    computation: () =>
      untracked(this.review).examples.map((): Draft => ({ passed: null, comment: "" })),
  });
  readonly current = computed(() => this.review().examples[this.index()]);
  readonly draft = computed(() => this.drafts()[this.index()]);
  readonly previous = computed(() => {
    const prior = this.review().previous?.result.reviewExamples?.[this.index()];
    return prior &&
      validExample(prior) &&
      JSON.stringify(prior.input) === JSON.stringify(this.current().input)
      ? prior
      : null;
  });
  readonly accepted = computed(() => this.drafts().filter((d) => d.passed === true).length);
  readonly rejected = computed(
    () => this.drafts().filter((d) => d.passed === false && d.comment.trim()).length,
  );
  readonly reviewed = computed(() => this.accepted() + this.rejected());
  readonly complete = computed(() => this.reviewed() === this.drafts().length);
  readonly hasDrafts = computed(() =>
    this.drafts().some((item) => item.passed !== null || !!item.comment.trim()),
  );
  readonly nextPendingIndex = computed(() => {
    const items = this.drafts();
    const total = items.length;
    if (!total) return -1;
    const currentIndex = this.index();
    for (let offset = 1; offset <= total; offset++) {
      const candidate = (currentIndex + offset) % total;
      const item = items[candidate];
      if (item.passed === null || (!item.passed && !item.comment.trim())) {
        return candidate;
      }
    }
    return -1;
  });

  update(change: Partial<Draft>) {
    this.drafts.update((items) =>
      items.map((item, index) => (index === this.index() ? { ...item, ...change } : item)),
    );
  }

  status(item: Draft) {
    if (item.passed === null) return "Pending";
    if (item.passed) return "Accepted";
    return item.comment.trim() ? "Rejected" : "Needs a reason";
  }

  submit() {
    if (!this.review().canReview || this.disabled() || !this.complete()) return;
    this.submitReview.emit(
      this.drafts().map((item) => ({ passed: item.passed === true, comment: item.comment.trim() })),
    );
  }
}
