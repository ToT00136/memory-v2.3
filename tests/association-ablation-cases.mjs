// Deterministic fixtures for comparing association expansion off/on.
// Every positive cross-topic case satisfies topic ∩ content ∩ query anchoring.
const ACCOUNT='a'.repeat(64), OTHER_ACCOUNT='b'.repeat(64);
const MEMBER='c'.repeat(64), OTHER_MEMBER='d'.repeat(64);
const CHAT='wechat:private:99123401', OTHER_CHAT='wechat:group:99123403';

function fact(label,{content,topicKey,subjectId=MEMBER,accountScope=ACCOUNT,chatKey=CHAT,
 slot='project_event',eventDate,sourceText=content,kind='event'}={}){
 return {label,subjectId,accountScope,chatKey,kind,slot,topicKey,content,sourceText,
  ...(eventDate?{eventDate}:{}),sourceIds:[`${String(fact.serial++).padStart(64,'0')}`]};
}
fact.serial=1;

const sameTopic=[
 fact('seed',{topicKey:'星河项目',content:'星河项目在2026-10-20启动开发。',sourceText:'记住，星河项目在2026-10-20启动开发。',eventDate:'2026-10-20'}),
 fact('successor',{topicKey:'星河项目',content:'星河项目在2026-10-24完成开发。',sourceText:'星河项目在2026-10-24完成开发。',eventDate:'2026-10-24'})
];

const sharedEntity=[
 fact('seed',{topicKey:'星河一期研发',content:'星河一期研发启动。',sourceText:'星河一期研发启动。'}),
 fact('candidate',{topicKey:'星河一期上线',content:'星河一期上线完成。',sourceText:'星河一期上线完成。'}),
 fact('unrelated',{topicKey:'月光计划',content:'月光计划完成。',sourceText:'月光计划完成。'})
];

const genericDecoy=[
 fact('seed',{topicKey:'A项目',content:'A项目上线完成。',sourceText:'A项目上线完成。'}),
 fact('generic-only',{topicKey:'B项目',content:'B项目上线完成。',sourceText:'B项目上线完成。'})
];

const homonymAmbiguity=[
 fact('seed',{topicKey:'星河科技',content:'星河科技近期扩建。',sourceText:'星河科技近期扩建。'}),
 fact('candidate-cafe',{topicKey:'星河咖啡馆',content:'星河咖啡馆近期扩建。',sourceText:'星河咖啡馆近期扩建。'}),
 fact('candidate-community',{topicKey:'星河社区',content:'星河社区近期扩建。',sourceText:'星河社区近期扩建。'})
];

const scopeFence=[
 fact('seed',{topicKey:'星河项目',content:'星河项目开始。',sourceText:'星河项目开始。'}),
 fact('foreign-chat',{topicKey:'星河项目',content:'星河项目在另一聊天完成。',sourceText:'星河项目在另一聊天完成。',chatKey:OTHER_CHAT}),
 fact('foreign-account',{topicKey:'星河项目',content:'星河项目在另一账号完成。',sourceText:'星河项目在另一账号完成。',accountScope:OTHER_ACCOUNT}),
 fact('foreign-member',{topicKey:'星河项目',content:'星河项目由另一成员完成。',sourceText:'星河项目由另一成员完成。',subjectId:OTHER_MEMBER})
];

const duplicateSeeds=[
 fact('seed-a',{topicKey:'容量项目',content:'容量项目的初步安排。',sourceText:'容量项目的初步安排。'}),
 fact('seed-b',{topicKey:'容量项目',content:'容量项目的第二项安排。',sourceText:'容量项目的第二项安排。'}),
 fact('candidate',{topicKey:'容量项目',content:'容量项目后续完成。',sourceText:'容量项目后续完成。'})
];

const budgetPressure=[fact('seed',{topicKey:'容量项目',content:'容量项目主线启动。',sourceText:'容量项目主线启动。'})];
for(let i=0;i<140;i++)budgetPressure.push(fact(`candidate-${String(i).padStart(3,'0')}`,{
 topicKey:'容量项目',content:`容量项目阶段记录${i}完成。`,sourceText:`容量项目阶段记录${i}完成。`
}));

export const associationAblationCases=[
 {name:'same-topic-successor',query:'星河项目后来进展如何？',subject:MEMBER,seedLabels:['seed'],records:sameTopic,expectedAssociations:['successor'],forbidden:[],reason:'同topic候选按既有时间关系扩展；topicKey与原始sourceText一致。'},
 {name:'cross-topic-shared-entity',query:'星河一期后续怎么样？',subject:MEMBER,seedLabels:['seed'],records:sharedEntity,expectedAssociations:['candidate'],forbidden:['unrelated'],reason:'跨topic只由星河连接；星河同时出现于两侧topicKey、content和query。'},
 {name:'generic-word-decoy',query:'项目上线后怎么样？',subject:MEMBER,seedLabels:['seed'],records:genericDecoy,expectedAssociations:[],forbidden:['generic-only'],reason:'项目/上线是泛词，不能作为跨topic共享实体。'},
 {name:'same-name-lexical-ambiguity',query:'星河后来有哪些进展？',subject:MEMBER,seedLabels:['seed'],records:homonymAmbiguity,expectedAssociations:['candidate-cafe','candidate-community'],observationExpectedAssociations:['candidate-cafe','candidate-community'],qualityRelevant:[],ambiguousLabels:['candidate-cafe','candidate-community'],forbidden:[],reason:'没有实体ID消歧；两个语义不同的同名记录都满足词面锚。记录当前词面结果用于观察，但这两个返回均为误关联候选，不作为质量正例。'},
 {name:'triple-scope-fence',query:'星河项目后续如何？',subject:MEMBER,seedLabels:['seed'],records:scopeFence,expectedAssociations:[],forbidden:['foreign-chat','foreign-account','foreign-member'],reason:'账号、聊天、成员各有一个诱饵；只允许同一三元作用域的记录进入候选。'},
 {name:'duplicate-seed-id-deduplicates-result',query:'容量项目后续进展如何？',subject:MEMBER,seedLabels:['seed-a','seed-b','seed-a'],records:duplicateSeeds,expectedAssociations:['candidate'],forbidden:[],reason:'重复seed不得导致候选重复输出；两条seed均明确传入且合计在MAX_SEEDS范围内，sourceText均包含topicKey。'},
 {name:'scan-budget-pressure-runtime',query:'容量项目各阶段进展如何？',subject:MEMBER,seedLabels:['seed'],records:budgetPressure,expectedAssociations:[],forbidden:budgetPressure.slice(1).map(x=>x.label),runtimeOnly:true,reason:'140个同topic候选超过MAX_SCAN=128预算；预期全闭合，不把部分扫描结果伪装成完整召回。'}
];

export default associationAblationCases;
