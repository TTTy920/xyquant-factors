import { fileURLToPath } from 'node:url';
import { apply as registerFileSystemSkills } from '@deepseek-ai/dsh-skill-filesystem';

export const name = 'xyquant-skills';
export const inject = ['skills'];

export function apply(ctx) {
  registerFileSystemSkills(ctx, {
    providerName: 'xyquant',
    includeDefaultRoots: false,
    bundledSkillDir: fileURLToPath(new URL('../skills/', import.meta.url)),
    watch: false,
  });
}
