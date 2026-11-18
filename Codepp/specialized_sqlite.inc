/* Included inside Engine::Checkpoint. Both writers use the same owner records. */

    struct ReturnStoredTopology {
        std::unordered_map<Blob,Blob> nodes,segments;

        bool contains(const Tree& path,const Tree& signs,const std::string& state,const ReturnNative::Node& node){
            if(nodes.empty())return false;
            const auto mask=pid_finite_returns::detail::unkey(state);
            const auto prior=nodes.find(tree_blob(tuple({path,signs,Tree(mask)})));
            if(prior==nodes.end())return false;
            const auto saved=read_tree(prior->second);
            const auto& v=fields(saved,7);
            const auto& cycle=node.cycle->states.front();
            if(mpz_cmp(natural_tree(v[0]).v,node.successor.v)||tree_size(v[1])!=node.distance||
               mpz_cmp(natural_tree(v[2]).v,cycle.v)||tree_size(v[3])!=node.phase)
                throw std::invalid_argument("conflicting return graph node");

            const auto offset=tree_size(v[5]);
            if(!node.distance){
                if(v[4].kind||offset||v[6].kind)throw std::invalid_argument("invalid stored return cycle node");
                return true;
            }
            auto segment_key=tree_blob(tuple({path,signs,v[4]}));
            auto segment=decoded.find(segment_key);
            if(segment==decoded.end()){
                const auto encoded=segments.find(segment_key);
                if(encoded==segments.end())throw std::invalid_argument("missing stored return segment");
                auto descriptor=read_tree(encoded->second);
                const auto& parts=fields(descriptor,2);
                const auto& states=fields(parts[0]);
                if(states.empty()||mpz_cmp(natural_tree(states.front()).v,natural_tree(v[4]).v))
                    throw std::invalid_argument("invalid stored return segment head");
                const auto join=nodes.find(tree_blob(tuple({path,signs,parts[1]})));
                if(join==nodes.end())throw std::invalid_argument("missing stored return segment join");
                auto anchor=read_tree(join->second);
                segment=decoded.emplace(std::move(segment_key),
                                        Segment{std::move(descriptor),std::move(anchor)}).first;
            }
            const auto& parts=fields(segment->second.descriptor,2);
            const auto& states=fields(parts[0]);
            const auto& anchor=fields(segment->second.anchor,7);
            if(offset>=states.size()||mpz_cmp(natural_tree(states[offset]).v,mask.v)||
               mpz_cmp(natural_tree(parts[1]).v,natural_tree(v[6]).v)||
               mpz_cmp(natural_tree(offset+1<states.size()?states[offset+1]:parts[1]).v,node.successor.v)||
               states.size()-offset>node.distance||node.distance-(states.size()-offset)!=tree_size(anchor[1])||
               mpz_cmp(natural_tree(anchor[2]).v,cycle.v)||tree_size(anchor[3])!=node.phase)
                throw std::invalid_argument("invalid stored return prefix attachment");
            return true;
        }
    private:
        struct Segment {Tree descriptor,anchor;};
        std::unordered_map<Blob,Segment> decoded;
    };
    template<class WordId,class RecipeId>
    sqlite3_int64 event_owner(const EventPlan& plan,const WordId& word_id,const RecipeId& recipe_id){
        std::vector<Tree> fields{Tree(std::size_t(1)),Tree(static_cast<std::size_t>(word_id(*plan.word))),
            plan.background?Tree(static_cast<std::size_t>(recipe_id(*plan.background))):Tree(),indices_tree(plan.map)};
        unsigned kind=9;
        if(plan.f||plan.d){
            std::vector<Tree> selected;
            const auto& rows=plan.f?plan.f->markers:plan.d->selected;
            for(std::size_t pc=0;pc<rows.size();++pc)if(rows[pc])selected.emplace_back(pc);
            fields.emplace_back(std::move(selected));
            kind=plan.f?10u:11u;
        }
        return store.object(kind,tree_blob(Tree(std::move(fields))));
    }

    void event_answer(sqlite3_int64 owner,const EventPlan& plan,const std::string& mask,const EventAnswer& hit){
        const unsigned slot=plan.f?85u:plan.d?95u:83u;
        store.entry(owner,slot,natural(mask_value(mask).v),tree_blob(event_tree(hit)));
    }

    template<class DeltaId>
    void event_snapshot(sqlite3_int64 owner,const EventPlan& plan,const DeltaId& delta_id){
        for(const auto& hit:plan.answers)event_answer(owner,plan,hit.first,hit.second);
        const unsigned slot=plan.f?86u:plan.d?97u:84u;
        for(const auto& item:plan.observations){
            auto key=tuple({Tree(std::get<0>(item.first)),Tree(std::get<1>(item.first)),
                            Tree(mask_value(std::get<2>(item.first)))});
            store.entry(owner,slot,tree_blob(key),tree_blob(Tree(static_cast<std::size_t>(item.second))));
        }
        if(plan.d)for(const auto& item:plan.d->transitions){
            const auto key=natural(mask_value(item.first).v);
            const auto& transition=item.second;
            store.entry(owner,96,key,uint_blob(delta_id(*transition.projection)));
            if(transition.has_endpoint)store.entry(owner,98,key,natural(transition.endpoint.v));
        }
        if(!plan.f)return;
        for(const auto& item:plan.f->links){
            const auto& link=item.second;
            std::vector<Tree> supplies;
            for(auto pair:link.supplies)supplies.push_back(tuple({Tree(pair.first),Tree(pair.second)}));
            store.entry(owner,87,natural(mask_value(item.first).v),
                        tree_blob(tuple({Tree(link.delay),Tree(link.next),Tree(std::move(supplies))})));
        }
        for(const auto& item:plan.f->prefixes){
            const auto& prefix=item.second;
            store.entry(owner,88,natural(mask_value(item.first).v),tree_blob(tuple({Tree(prefix.steps),
                Tree(prefix.terminal),Tree(static_cast<std::size_t>(store.matrix(prefix.matrix->matrix)))})));
        }
        for(const auto& item:plan.f->fusions){
            Tree value;
            if(item.second){
                std::vector<Tree> blocks,pred;
                for(const auto& block:item.second->blocks)blocks.push_back(tuple({Tree(block.part),
                    Tree(block.mask),indices_tree(block.active),
                    Tree(static_cast<std::size_t>(store.matrix(block.matrix->matrix)))}));
                for(auto v:item.second->graph->pred){
                    Z predecessor;
                    if(v==pending)mpz_set_si(predecessor.v,-1);
                    else predecessor=size_number(v);
                    pred.emplace_back(predecessor);
                }
                value=tuple({Tree(std::size_t(1)),Tree(std::move(blocks)),Tree(std::move(pred))});
            }
            store.entry(owner,91,natural(mask_value(item.first).v),tree_blob(value));
        }
        for(const auto& item:plan.f->zeros)for(const auto& answer:item.second)
            store.entry(owner,94,tree_blob(tuple({Tree(mask_value(item.first)),Tree(answer.first)})),
                        tree_blob(answer.second.finite?Tree(answer.second.step):Tree()));
        for(const auto& item:plan.f->supplies)for(const auto& answer:item.second){
            Z pc;
            if(answer.second.pc==pending)mpz_set_si(pc.v,-1);
            else pc=size_number(answer.second.pc);
            store.entry(owner,89,tree_blob(tuple({Tree(mask_value(item.first)),Tree(answer.first)})),
                        tree_blob(tuple({Tree(answer.second.pass),Tree(pc)})));
        }
    }

    sqlite3_int64 resource_identity(sqlite3_int64 matrix,const RectRows& debit){
        std::vector<Tree> rows;
        for(const auto& terms:debit){
            std::vector<Tree> row;
            for(const auto& term:terms)row.push_back(tuple({Tree(term.first),Tree(term.second)}));
            rows.emplace_back(std::move(row));
        }
        return store.object(15,tree_blob(tuple({Tree(std::size_t(1)),
            Tree(static_cast<std::size_t>(matrix)),Tree(std::move(rows))})));
    }
    sqlite3_int64 resource_identity(const Matrix& matrix,const RectRows& debit){
        return resource_identity(store.matrix(matrix),debit);
    }

    template<class RecipeId,class ResourceId>
    void resource_snapshot(sqlite3_int64 word,const ResourcePlan& plan,const RecipeId& recipe_id,
                           const ResourceId& resource_id){
        const auto owner=store.object(14,tree_blob(tuple({Tree(std::size_t(1)),
            Tree(static_cast<std::size_t>(word)),indices_tree(plan.resources),vector_tree(plan.weights)})));
        for(const auto& item:plan.nodes){
            const auto& node=item.second;
            const Z mask(item.first);
            const auto key=tuple({Tree(plan.phase(mask)),Tree(mask)});
            const auto id=node.op?resource_id(*node.op):
                resource_identity(Impl::resource_matrix(node.sparse->state),node.sparse->debit);
            store.entry(owner,101,tree_blob(key),tree_blob(tuple({Tree(std::size_t(1)),Tree(node.next),
                Tree(node.barrier==pending?std::size_t(0):node.barrier+1),
                Tree(static_cast<std::size_t>(id))})));
        }
        for(const auto& item:plan.blocks){
            const auto& masks=item.second.masks;
            const auto active=masks.empty()?Z(item.first):plan.phase(masks.front());
            store.entry(owner,103,tree_blob(tuple({Tree(active),vector_tree(masks)})),
                        uint_blob(resource_id(*item.second.op)));
        }
        const auto tail=[&](unsigned slot,const std::shared_ptr<Recipe>& recipe,const std::vector<std::size_t>& map){
            store.entry(owner,slot,Blob(),tree_blob(tuple({Tree(std::size_t(1)),
                recipe?Tree(static_cast<std::size_t>(recipe_id(*recipe))):Tree(),indices_tree(map)})));
        };
        if(plan.tail_ready)tail(104,plan.tail,plan.tail_map);
        if(plan.ordinary_ready)tail(105,plan.ordinary,plan.ordinary_map);
    }

    template<class RecipeId>
    void reduction_snapshot(sqlite3_int64 word,const ReductionPlan& plan,const RecipeId& recipe_id){
        std::vector<Tree> pairs;
        for(auto pair:plan.pairs)pairs.push_back(tuple({Tree(pair.first),Tree(pair.second)}));
        const auto owner=store.object(13,tree_blob(tuple({Tree(std::size_t(1)),Tree(static_cast<std::size_t>(word)),
            indices_tree(plan.dead),Tree(std::move(pairs))})));
        for(const auto& item:plan.modes){
            const auto& mode=item.second;
            store.entry(owner,100,tree_blob(signs_tree(item.first)),tree_blob(tuple({Tree(std::size_t(1)),
                mode.recipe?Tree(static_cast<std::size_t>(recipe_id(*mode.recipe))):Tree(),indices_tree(mode.map)})));
        }
    }

    template<class RecipeId,class ResourceId>
    void extension_snapshot(Impl& impl,sqlite3_int64 word_id,const Word& word,const RecipeId& recipe_id,
                            const ResourceId& resource_id){
        const auto& plan=*word.extension();
        Tree certificate;
        ReturnPlan* returns=nullptr;
        if(plan.kind==1){
            const auto tail=plan.tail?Tree(static_cast<std::size_t>(recipe_id(*plan.tail))):Tree();
            certificate=prefix_tree(plan,tail);
        }else if(plan.kind==2)certificate=pair_tree(*plan.pair);
        else if(plan.kind==3){
            returns=&impl.returns_plan(*impl.words.at(word.id));
            certificate=return_spec_tree(*returns);
        }else throw std::logic_error("unknown extension persistence family");
        const auto owner=store.object(16,tree_blob(tuple({Tree(std::size_t(1)),
            Tree(static_cast<std::size_t>(word_id)),Tree(static_cast<std::size_t>(plan.kind)),std::move(certificate)})));
        if(plan.kind==2)for(const auto& item:plan.pair->phases){
            const auto& phase=*item.second;
            const auto mode=signs_tree(phase.mode);
            for(const auto& item2:phase.nodes){
                const auto& node=item2.second;
                store.entry(owner,110,tree_blob(tuple({mode,Tree(phase.active),Tree(mask_value(item2.first))})),
                    tree_blob(tuple({Tree(node.next),optional_index(node.barrier),
                                    Tree(static_cast<std::size_t>(resource_id(*node.op)))})));
            }
            for(const auto& item2:phase.blocks)
                store.entry(owner,111,tree_blob(tuple({mode,Tree(phase.active),vector_tree(item2.second.masks)})),
                            tree_blob(Tree(static_cast<std::size_t>(resource_id(*item2.second.op)))));
        }
        std::optional<ReturnStoredTopology> topology;
        if(returns) return_records(*returns,[&](const Matrix& matrix,const RectRows& debit){
            return static_cast<std::size_t>(resource_identity(matrix,debit));
        },[&](unsigned slot,const Tree& key,const Tree& value){
            store.entry(owner,slot,tree_blob(key),tree_blob(value));
        },[&](const Tree& path,const Tree& signs,const std::string& mask,const ReturnNative::Node& node){
            if(!topology){
                topology.emplace();
                // Read under the checkpoint lock. Another session may have extended this owner.
                Statement rows(sql,"SELECT slot,key,value FROM d0_entries WHERE owner=?1 AND slot IN (123,124)");
                rows.id(1,owner);
                while(rows.step()==SQLITE_ROW){
                    auto& facts=rows.id(0)==123?topology->segments:topology->nodes;
                    facts.emplace(rows.blob(1),rows.blob(2));
                }
            }
            return topology->contains(path,signs,mask,node);
        });
    }

    template<class WordRange,class ResourceRange,class DeltaRange,class WordId,class RecipeId>
    void specialized(Impl& impl,const WordRange& words,const ResourceRange& resources,const DeltaRange& deltas,
                     const WordId& word_id,const RecipeId& recipe_id){
        std::unordered_map<const ResourceOperator*,sqlite3_int64> resource_ids;
        const auto resource_id=[&](const ResourceOperator& op){
            const auto known=resource_ids.find(&op);
            if(known!=resource_ids.end())return known->second;
            return resource_ids.emplace(&op,resource_identity(op.matrix->matrix,op.debit)).first->second;
        };
        std::unordered_map<const SparseOperator*,sqlite3_int64> delta_ids;
        const auto delta_id=[&](const SparseOperator& op){
            const auto known=delta_ids.find(&op);
            if(known!=delta_ids.end())return known->second;
            return delta_ids.emplace(&op,store.object(12,tree_blob(delta_operator_tree(op)))).first->second;
        };
        for(const auto* op:deltas)delta_id(*op);
        for(const auto* op:resources){
            const auto id=resource_id(*op);
            for(std::size_t bit=0;bit<op->powers.size();++bit){
                const auto square=op->powers[bit].lock();
                if(!square)throw std::logic_error("expired resource square");
                store.entry(id,102,uint_blob(bit+1),uint_blob(resource_id(*square)));
            }
        }
        bool extended=false;
        for(const auto* word:words){
            if(word->event_plan){
                const auto& plan=*word->event_plan;
                event_snapshot(event_owner(plan,word_id,recipe_id),plan,delta_id);
            }
            if(word->resource())resource_snapshot(word_id(*word),*word->resource(),recipe_id,resource_id);
            if(word->reduction())reduction_snapshot(word_id(*word),*word->reduction(),recipe_id);
            if(word->extension()){
                extension_snapshot(impl,word_id(*word),*word,recipe_id,resource_id);
                extended=true;
            }
            const auto activity=impl.activities.find(word->id);
            if(activity!=impl.activities.end()){
                const auto id=store.object(17,tree_blob(tuple({Tree(std::size_t(1)),
                    Tree(static_cast<std::size_t>(word_id(*word)))})));
                store.entry(id,112,Blob(),tree_blob(activity_tree(activity->second->snapshot())));
                extended=true;
            }
        }
        if(extended)sql.exec("UPDATE d0_meta SET value='pid-d0-sqlite-v2' WHERE key='format' AND value='pid-d0-sqlite-v1'");
    }
