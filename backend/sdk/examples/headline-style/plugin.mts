import type { Headline, HeadlineResult } from './headline';

function invoke(step: string, { headline }: Headline, config: {edition?: string} = {}): HeadlineResult {
  const text = headline.trim();
  const caption = step.endsWith('/upper') ? text.toUpperCase() : text.charAt(0).toUpperCase() + text.slice(1);
  return config.edition ? config.edition + ': ' + caption : caption;
}
