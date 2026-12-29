# ==============================================================================
# TEST JSON SCHEMA
# ==============================================================================
# PURPOSE:
# Verify the structural and executable contracts of exported O schemas.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Regression assertions for schema generation and accepted data.
# Delegates: Schema validation to O.
# ==============================================================================

import os
import runpy

from almasi import a, o


class TestJsonSchema(o.Tester):
	RUNTIME_PREFIX = 'o_json_schema_'

	# Determine whether the native validator accepts a test value.
	# ----------------------------------------------------------------------
	@staticmethod
	def _is_valid(schema, value):
		try:
			o.JsonSchema.validate(schema, value)
			result = True
		except TypeError:
			result = False

		return result


	# ----------------------------------------------------------------------
	@classmethod
	def test_plain_t_has_no_single_schema(cls):
		raised = False

		try:
			o.T.to_json_schema()
		except TypeError as e:
			raised = '`o.T` has no single JSON schema' in str(e)

		assert raised == True

	# ----------------------------------------------------------------------
	@classmethod
	def test_atomic_schema(cls):
		assert o.Str.to_json_schema() == { 'type' : 'string' }
		assert o.Bytes.to_json_schema() == { 'type' : 'string', 'format' : 'binary' }

		binary = {'type': 'string', 'format': 'binary'}
		fields = o.JsonSchema.from_fields({'raw': bytes, 'atom': o.Bytes, 'many': list[bytes]})

		assert fields['properties'] == {
			'raw'  : binary,
			'atom' : binary,
			'many' : {'type': 'array', 'items': binary},
		}

		assert o.Int.to_json_schema() == { 'type' : 'integer' }
		assert o.Float.to_json_schema() == { 'type' : 'number' }
		assert o.Bool.to_json_schema() == { 'type' : 'boolean' }
		assert o.Null.to_json_schema() == { 'type' : 'null' }

	# ----------------------------------------------------------------------
	@classmethod
	def test_list_schema(cls):
		state = cls._patch_runtime()

		try:
			root_name    = os.path.basename(state['root'])
			ListOfString = o.T.extend(f'JsonSchemaListOfString_{root_name}', list[str])

			assert ListOfString.to_json_schema() == {
				'type'  : 'array',
				'items' : { 'type' : 'string' },
			}
		finally:
			cls._restore_runtime(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_dict_schema(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			DictOfInt = o.T.extend(f'JsonSchemaDictOfInt_{root_name}', dict[str, int])

			assert DictOfInt.to_json_schema() == {
				'type'                 : 'object',
				'additionalProperties' : { 'type' : 'integer' },
			}
		finally:
			cls._restore_runtime(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_object_schema_uses_declared_fields(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			User = o.T.extend(
				f'JsonSchemaUser_{root_name}',
				name=str,
				age=o.F(int, default=None),
			)

			assert User.to_json_schema() == {
				'type'                 : 'object',
				'properties'           : {
					'description' : { 'type' : 'string' },
					'name' : { 'type' : 'string' },
					'age'  : { 'type' : ['integer', 'null'] },
				},
				'required'             : ['name'],
				'additionalProperties' : False,
			}
		finally:
			cls._restore_runtime(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_object_schema_uses_defs_for_nested_child(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Child     = o.T.extend(f'JsonSchemaChild_{root_name}', name=str)
			Parent    = o.T.extend(f'JsonSchemaParent_{root_name}', child=Child)

			assert Parent.to_json_schema() == {
				'type'                 : 'object',
				'properties'           : {
					'description' : { 'type' : 'string' },
					'child' : { '$ref' : f'#/$defs/{Child.__proto__}' },
				},
				'required'             : ['child'],
				'additionalProperties' : False,
				'$defs'                : {
					Child.__proto__ : {
						'type'                 : 'object',
						'properties'           : {
							'description' : { 'type' : 'string' },
							'name' : { 'type' : 'string' },
						},
						'required'             : ['name'],
						'additionalProperties' : False,
					}
				},
			}
		finally:
			cls._restore_runtime(state)

	# Filter only generated fields, including nested objects, without changing the full type schema.
	# ----------------------------------------------------------------------
	@classmethod
	def test_prompt_schema_filters_nested_fields(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Child = o.T.extend(
				f'PromptSchemaChild_{root_name}',
				seen   = o.F(str),
				hidden = o.F(str, default=None, prompt=False),
			)
			Parent = o.T.extend(
				f'PromptSchemaParent_{root_name}',
				events    = o.F(list[Child]),
				show_time = o.F(str, default=None, prompt=False),
			)

			full      = Parent.to_json_schema()
			generated = Parent.to_prompt_schema()
			child_id  = Child.__proto__

			assert 'show_time' in full['properties']
			assert 'show_time' not in generated['properties']
			assert 'show_time' not in generated.get('required', [])
			assert 'hidden' in full['$defs'][child_id]['properties']
			assert 'hidden' not in generated['$defs'][child_id]['properties']
			assert 'seen' in generated['$defs'][child_id]['properties']
			assert Parent.to_json_schema() == full
			assert "'show_time'" not in Parent.to_prompt()
			assert "'hidden'" not in Parent.to_prompt()
			assert "'seen'" in Parent.to_prompt()

			parent = Parent(events=[Child(seen='visible')])
			assert parent.show_time is None
			parent.show_time = '2026-10-30T12:00:00+00:00'
			assert parent.show_time == '2026-10-30T12:00:00+00:00'
		finally:
			cls._restore_runtime(state)

	# Preserve optionality for defaults, nullable unions, and required unions.
	# ----------------------------------------------------------------------
	@classmethod
	def test_schema_optional_fields_and_unions(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Example = o.T.extend(
				f'JsonSchemaOptionality_{root_name}',
				required         = o.F(str),
				defaulted        = o.F(str, default='ready'),
				default_null     = o.F(str, default=None),
			)

			schema     = Example.to_json_schema()
			properties = schema['properties']

			assert schema['required'] == ['required']
			assert properties['required'] == { 'type' : 'string' }
			assert properties['defaulted'] == { 'type' : 'string' }
			assert properties['default_null'] == { 'type' : ['string', 'null'] }
			assert o.JsonSchema._get_annotation_schema(str | int, {}, ()) == {
				'anyOf' : [{ 'type' : 'integer' }, { 'type' : 'string' }]
			}
			assert o.JsonSchema._get_annotation_schema(str | None, {}, ()) == {
				'anyOf' : [{ 'type' : 'null' }, { 'type' : 'string' }]
			}
		finally:
			cls._restore_runtime(state)

	# Keep shared child definitions reusable and preserve unsupported-key errors.
	# ----------------------------------------------------------------------
	@classmethod
	def test_schema_repeated_children_and_dict_key_errors(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Child = o.T.extend(f'JsonSchemaSharedChild_{root_name}', value=str)
			Pair = o.T.extend(
				f'JsonSchemaSharedPair_{root_name}',
				left  = o.F(Child),
				right = o.F(Child),
			)
			schema = Pair.to_json_schema()
			child_ref = { '$ref' : f'#/$defs/{Child.__proto__}' }

			assert schema['properties']['left'] == child_ref
			assert schema['properties']['right'] == child_ref
			assert len(schema['$defs']) == 1
			assert schema['required'] == ['left', 'right']

			Invalid = o.T.extend(f'JsonSchemaInvalidKeys_{root_name}', dict[int, str])
			raised = False

			try:
				Invalid.to_json_schema()
			except TypeError as error:
				raised = 'JSON schema requires string dict keys' in str(error)

			assert raised
		finally:
			cls._restore_runtime(state)

	# Accept missing, null and valid records, but not arbitrary child data.
	# ----------------------------------------------------------------------
	@classmethod
	def test_nullable_record_validation(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Child     = o.T.extend(f'JsonSchemaNullableChild_{root_name}', name=str)
			Parent    = o.T.extend(
				f'JsonSchemaNullableParent_{root_name}',
				required = o.F(Child),
				optional = o.F(Child, default=None),
			)

			for schema in (Parent.to_json_schema(), Parent.to_prompt_schema()):

				child_ref = {'$ref': f'#/$defs/{Child.__proto__}'}

				assert schema['properties']['required'] == child_ref
				assert schema['properties']['optional'] == {
					'anyOf': [child_ref, {'type': 'null'}]
				}

				for value in ({}, {'optional': None}, {'optional': {'name': 'Grace'}}):
					assert cls._is_valid(schema, {'required': {'name': 'Ada'}, **value})

				for value in (False, 42, [], {}, {'name': 42}, {'name': 'Grace', 'extra': True}):
					assert not cls._is_valid(schema, {'required': {'name': 'Ada'}, 'optional': value})

				assert not cls._is_valid(schema, {'required': None})
				assert not cls._is_valid(schema, {'optional': None})

		finally:
			cls._restore_runtime(state)

	# Preserve the reference at every recursive level, including null leaves.
	# ----------------------------------------------------------------------
	@classmethod
	def test_nullable_recursive_record_validation(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Node      = o.T.extend(f'JsonSchemaNullableNode_{root_name}', name=str)

			Node.child = o.F(Node, default=None)

			schema    = Node.to_json_schema()



			for value in (
				{'name': 'root'},
				{'name': 'root', 'child': None},
				{'name': 'root', 'child': {'name': 'leaf'}},
				{'name': 'root', 'child': {'name': 'leaf', 'child': None}},
			):
				assert cls._is_valid(schema, value), value

			for value in (
				{'name': 'root', 'child': {}},
				{'name': 'root', 'child': {'name': 'leaf', 'child': 1}},
				{'name': 'root', 'child': {'name': 'leaf', 'extra': True}},
			):
				assert not cls._is_valid(schema, value), value

		finally:
			cls._restore_runtime(state)

	# Preserve existing nullable primitive, collection and union semantics.
	# ----------------------------------------------------------------------
	@classmethod
	def test_nullable_value_validation(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Example   = o.T.extend(
				f'JsonSchemaNullableValues_{root_name}',
				text   = o.F(str, default=None),
				items  = o.F(list[int], default=None),
				values = o.F(dict[str, int], default=None),
			)

			schema    = Example.to_json_schema()



			assert cls._is_valid(schema, {})
			assert cls._is_valid(schema, {'text': None, 'items': None, 'values': None})
			assert cls._is_valid(schema, {'text': 'ok', 'items': [1], 'values': {'a': 1}})
			assert not cls._is_valid(schema, {'text': 1})
			assert not cls._is_valid(schema, {'items': ['bad']})
			assert not cls._is_valid(schema, {'values': {'a': 'bad'}})
			# Validate union annotations independently of O's type embodiment.
			# --------------------------------------------------------------
			union_schema = o.JsonSchema._get_annotation_schema(str | int | None, {}, ())


			for value in (None, 'ok', 2):
				assert cls._is_valid(union_schema, value)

			assert not cls._is_valid(union_schema, [])

		finally:
			cls._restore_runtime(state)

	# Compare representative schemas with the archive except its known defect.
	# ----------------------------------------------------------------------
	@classmethod
	def test_schema_matches_preserved_implementation(cls):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			path      = os.path.join(os.path.dirname(__file__), '..', '_json_schema.py')
			legacy    = runpy.run_path(path)['JsonSchema']

			Child = o.T.extend(
				f'JsonSchemaLegacyChild_{root_name}',
				name     = o.F(str),
				nickname = o.F(str, default=None),
			)
			Parent = o.T.extend(
				f'JsonSchemaLegacyParent_{root_name}',
				first        = o.F(Child),
				second       = o.F(Child, default=None),
				many         = o.F(list[Child]),
				by_name      = o.F(dict[str, Child]),
				with_default = o.F(str, default='ready'),
			)

			for target in (o.Int, o.Str, o.Null, Child):
				assert target.to_json_schema() == legacy.build(target)

			# The archive combines a record reference and null conjunctively.
			# Preserve every other constraint, but correct this alternative.
			# --------------------------------------------------------------
			expected = legacy.build(Parent)
			expected['properties']['second'] = {
				'anyOf': [{'$ref': f'#/$defs/{Child.__proto__}'}, {'type': 'null'}]
			}

			assert Parent.to_json_schema() == expected

			assert (
				o.JsonSchema._get_annotation_schema(str | int | None, {}, ())
				== legacy._get_annotation_schema(str | int | None, {}, ())
			)
		finally:
			cls._restore_runtime(state)

	# Reuse one definition across named fields without creating ontology entities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_named_fields(
		cls
	):
		state = cls._patch_runtime()

		try:
			root_name = os.path.basename(state['root'])
			Child     = o.T.extend(f'JsonSchemaFieldsChild_{root_name}', name=str)

			Child.next = o.F(Child, default=None)

			with a.services.Tracker.track_writes() as changes:
				schema = o.JsonSchema.from_fields({'first': Child, 'second': Child, 'age': o.Int})

			assert not changes.observed_ids
			assert schema['required'] == ['first', 'second', 'age']
			assert list(schema['$defs']) == [Child.__proto__]
			assert schema['properties']['first'] == schema['properties']['second']

			value     = {'first': {'name': 'Ada', 'next': {'name': 'Grace'}}, 'second': {'name': 'Lin'}, 'age': 42}

			assert cls._is_valid(schema, value)
			assert not cls._is_valid(schema, {**value, 'age': '42'})
			assert not cls._is_valid(schema, {**value, 'second': {}})
			assert not cls._is_valid(schema, {**value, 'extra': True})
		finally:
			cls._restore_runtime(state)


	# Verify native validation of the complete serialization vocabulary.
	# ----------------------------------------------------------------------
	@classmethod
	def test_serialization_schema_validation(cls):
		schema = o.json.SerializerSchema
		value  = {'classes': {}, 'instance': {'__class__': 'o.T', 'child': {'x': [1, None]}}}

		assert o.JsonSchema.validate(schema, value) is value

		for invalid in (
			{},
			{'classes': {}, 'instance': {'__class__': ''}},
			{'classes': {}, 'instance': {'__class__': 'o.T', 'child': {'__class__': 1}}},
			{'classes': {}, 'instance': {'__class__': 'o.T', '__value__': []}},
			{'classes': {'o.T.X': {'field': {}}}, 'instance': {'__class__': 'o.T.X'}}
		):
			assert not cls._is_valid(schema, invalid)

	# Preserve data identity and reject invalid numbers and mismatched atomic types.
	# ----------------------------------------------------------------------
	@classmethod
	def test_type_validation(cls):
		assert o.Int.validate(42) == 42
		assert o.Int.validate(42.0) == 42.0
		assert o.Float.validate(42) == 42
		assert not cls._is_valid(o.Int.to_json_schema(), True)
		assert not cls._is_valid(o.Int.to_json_schema(), '42')

		value = {'a': [1, None, {'b': True}]}
		assert o.Dict.validate(value) is value

		for invalid in (float('nan'), float('inf'), -float('inf')):
			try:
				o.Float.validate(invalid)
			except ValueError:
				assert True
			else:
				assert False

if __name__ == '__main__':
	TestJsonSchema.run()
