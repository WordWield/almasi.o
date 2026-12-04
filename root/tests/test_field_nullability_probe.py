# ==============================================================================
# FIELD NULLABILITY PROBE
# ==============================================================================
# PURPOSE:
# Compare the original field default law with actual constructor and assignment
# behavior without Strict, Controller, MCP or runtime modifications.
# ==============================================================================

from almasi import o


class TestFieldNullabilityProbe(o.Tester):

	# Exercise the same field law across atomic, collection and record types.
	# ----------------------------------------------------------------------
	@classmethod
	def test_default_law(cls):
		Child = o.T.extend('FieldNullabilityProbeChild', name=str)
		cases = (
			('Int', int, 7),
			('Float', float, 1.25),
			('Str', str, 'ready'),
			('Bool', bool, True),
			('List', list[int], [1]),
			('Dict', dict[str, int], {'a': 1}),
			('Record', Child, {'name': 'Ada'})
		)
		failures = []

		for name, annotation, sample in cases:
			for default_name, default in (
				('Undefined', o.Undefined),
				('None', None),
				('Value', sample)
			):
				Example = o.T.extend(
					'FieldNullabilityProbe' + name + default_name,
					item=o.F(annotation, default=default)
				)

				for operation in ('value', 'omit', 'construct_none', 'assign_none', 'construct_null', 'assign_null'):
					expect_error = (
						default is o.Undefined if operation == 'omit' else
						default is not None if operation.endswith(('none', 'null')) else
						False
					)
					label = f'{name:6} {default_name:9} {operation:15}'
					try:
						if operation == 'omit':
							obj = Example()
							actual = obj.item
							data = obj.to_data()
							matches = not expect_error and actual == default and 'item' not in data
						elif operation == 'value':
							obj = Example(item=sample)
							data = obj.to_data()
							matches = data == {'item': sample}
						else:
							value = o.Null(None) if operation.endswith('null') else None

							if operation.startswith('construct'):
								obj = Example(item=value)
							else:
								obj = Example(item=sample)
								obj.item = value

							data = obj.to_data()
							matches = not expect_error and obj.item is None and data == {'item': None}

						outcome = repr(data)
					except (TypeError, ValueError) as error:
						matches = expect_error
						outcome = f'{type(error).__name__}: {error}'
					except Exception as error:
						matches = False
						outcome = f'{type(error).__name__}: {error}'

					print(f'{label} | {"PASS" if matches else "FAIL"} | {outcome}', flush=True)

					if not matches:
						failures.append(label)

		print(f'FIELD PROBE: {len(failures)} mismatches out of {len(cases) * 3 * 6} checks', flush=True)
		assert not failures, failures
