import fs from 'node:fs/promises';
import {exportResearch} from './export_research.mjs';
const [input,output]=process.argv.slice(2);
if(!input||!output)throw new Error('Usage: node export_results.mjs result.json output.xlsx');
await exportResearch(JSON.parse(await fs.readFile(input,'utf8')),output);
